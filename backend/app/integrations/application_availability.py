"""Read-only evidence that a specific vacancy accepts applications."""

from datetime import UTC, datetime
import re
from time import monotonic
from typing import Callable
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from lxml import etree, html

from app.integrations.hunt_sources import HuntSources, REMOTE, source_name
from app.integrations.indexed_job_evidence import closed_listing, vacancy_expiry
from app.integrations.job_boards import BOARDS, Listing, _listing_url
from app.integrations.workday_verification import check_workday, workday_posting
from app.integrations.job_verification import PublicPostingVerifier, SourceCheck, _posting_id, discovered_ats_posting

_BOARDS = {board.key: board for board in BOARDS}
_EMAIL_INSTRUCTION = re.compile(r"\b(?:email|send|submit)\b.{0,90}\b(?:apply|application|résumé|resume|cv)\b|"
                                r"\bapply\b.{0,55}\b(?:email|e-mail)\b", re.I)
_BLOCKED = re.compile(r"\b(?:captcha|verify (?:that )?you are human|access denied|sign in to apply|enable javascript to continue)\b", re.I)
_CONTACT = re.compile(r"mailto:[a-z0-9.!#$%&'*+/=?^_{}|~-]+@([a-z0-9.-]+)(?:\?[^#\s]*)?\Z", re.I)


def application_stop(listing: Listing, now: datetime) -> str | None:
    deadline = listing.expires_at or vacancy_expiry(listing.description)
    if listing.source_expired or (deadline and deadline <= now):
        return "expired"
    if listing.source_closed or closed_listing(listing.job_title, listing.description, now):
        return "closed"
    return None


def page_evidence(node, employer_host: str, *, title: str = "", now: datetime | None = None,
                  form_action_allowed: Callable[[str], bool] | None = None) -> tuple[str, str]:
    if node is None:
        return "unverified", "The destination returned no usable application page."
    now = now or datetime.now(UTC)
    text = " ".join(node.xpath(".//text()[not(ancestor::script or ancestor::style)]"))
    text = " ".join(text.split())
    if _BLOCKED.search(text[:4000]):
        return "unverified", "The application destination requires access or verification."
    expiry = vacancy_expiry(text)
    if expiry and expiry <= now:
        return "expired", "The application deadline on the employer page has passed."
    if closed_listing(title, text, now):
        return "closed", "The employer application page explicitly reports closure."
    for form in node.xpath(".//form"):
        if form.xpath("ancestor-or-self::*[@hidden or @aria-hidden='true']"):
            continue
        if (action := form.get("action", "").strip()) and form_action_allowed is not None and not form_action_allowed(action):
            continue
        available = form.xpath(".//input[not(@disabled or @type='hidden' or ancestor::fieldset[@disabled])]")
        fields = " ".join(f"{item.get('name', '')} {item.get('type', '')} {item.get('id', '')}" for item in available)
        if (re.search(r"\bemail\b", fields, re.I) and re.search(r"\b(?:file|resume|first.name|last.name)\b", fields, re.I)
                and form.xpath(".//button[not(@disabled or ancestor::fieldset[@disabled]) and (@type='submit' or not(@type))] | "
                               ".//input[@type='submit' and not(@disabled or ancestor::fieldset[@disabled])]")):
            return "open", "The posting has an available job-specific application form."
    for anchor in node.xpath(".//a[starts-with(@href,'mailto:')]"):
        address = _CONTACT.fullmatch(anchor.get("href"))
        if not address or address[1].casefold().removeprefix("www.") != employer_host.casefold().removeprefix("www."):
            continue
        context = " ".join(anchor.getparent().text_content().split())
        if _EMAIL_INSTRUCTION.search(context) or re.search(r"\bapply\b", anchor.text_content(), re.I):
            return "open", "The employer publishes email application instructions for this vacancy."
    return "unverified", "The posting is visible, but an active application channel was not confirmed."


class ApplicationVerifier:
    def __init__(self, client: httpx.Client, *, deadline: float):
        self.client, self.deadline = client, deadline
        self.careers = HuntSources(client, deadline=deadline)
        self.ats = PublicPostingVerifier(client, deadline=deadline)
        self._robots: dict[str, RobotFileParser | None] = {}

    def _allowed(self, host, target):
        if host not in self._robots:
            reply = self.client.get(f"https://{host}/robots.txt", follow_redirects=False)
            if reply.status_code not in {200, 404, 410} or len(reply.content) > 128_000:
                return False
            robot = RobotFileParser()
            if reply.status_code == 200:
                robot.parse(reply.text.splitlines())
            else:
                robot.allow_all = True
            self._robots[host] = robot
        return self._robots[host].can_fetch("AutonomousJobHunter", target)

    def _destination(self, url, allowed):
        for _ in range(3):
            if monotonic() >= self.deadline or not allowed(url):
                return "unverified", "The application destination did not retain a supported posting identity.", None
            host = urlsplit(url).hostname
            if not self._allowed(host, url):
                return "unverified", "Reading the application destination is unavailable or disallowed.", None
            with self.client.stream("GET", url, follow_redirects=False,
                                    headers={"User-Agent": "AutonomousJobHunter"}) as response:
                if response.is_redirect:
                    # Only previously supported vendor/employer paths for this exact vacancy.
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                if response.status_code == 410:
                    return "closed", "The exact application destination was explicitly removed.", url
                if response.status_code != 200:
                    return "unverified", "The application destination did not confirm current availability.", url
                body = bytearray()
                for chunk in response.iter_bytes(16_384):
                    body.extend(chunk)
                    if len(body) > 1_200_000 or monotonic() >= self.deadline:
                        return "unverified", "The application destination exceeded its verification limit.", url
                document = html.fromstring(bytes(body))
                primary = document.xpath("//main") or document.xpath("//body")
                return (*page_evidence(primary[0] if primary else None, host,
                                       form_action_allowed=lambda action: allowed(urljoin(url, action))), url)
        return "unverified", "The application destination exceeded its redirect limit.", None

    def check(self, job: Listing) -> SourceCheck:
        now = datetime.now(UTC)
        if state := application_stop(job, now):
            return SourceCheck(availability="unavailable", application_status=state, checked_at=now,
                               evidence="The advertised deadline passed." if state == "expired"
                               else "The listing explicitly reports closure.", application_source=job.source_url,
                               attempted=False)
        if monotonic() >= self.deadline:
            return SourceCheck(availability="uncertain", application_status="unverified", checked_at=now,
                               evidence="The search reached its verification limit.", attempted=False)
        if job.search_track == "local" and (workday := workday_posting(job)):
            return check_workday(self.client, self.deadline, self._allowed, workday, job)
        board = _BOARDS.get(job.source_key)
        if board:
            base = self.ats.check(job.source_key, job.source_url, job.external_job_id, application_only=True)
        elif source_name(job.source_key):
            base = self.careers.verify(job, application_only=True)
        elif dynamic := discovered_ats_posting(job):
            board, detail, identifier = dynamic
            base = self.ats.check_board(board, detail, identifier, application_only=True)
        else:
            return SourceCheck(availability="uncertain", application_status="unverified", checked_at=now,
                               evidence="An independent application channel is unavailable for this indexed lead.",
                               attempted=False)
        if base.application_status and base.application_status != "open":
            return base
        if base.availability != "verified_open" or not base.listing or base.identity_issue or base.destination_issue:
            return base.model_copy(update={"application_status": "unverified", "availability": "uncertain"})
        current = base.listing
        if state := application_stop(current, now):
            return base.model_copy(update={"availability": "unavailable", "application_status": state,
                                           "application_source": current.source_url,
                                           "evidence": "The current source reports closure or expiry."})
        if current.source_key == REMOTE and base.application_status == "open":
            return base
        # For a local ATS vacancy, the official detail and official
        # application can redirect to each other, but not to another posting.
        local_ats = board is not None and job.search_track == "local"
        def same_posting(value):
            return bool(_listing_url(value, board, current.external_job_id, apply=True)
                        or _posting_id(board, value) == current.external_job_id)

        def with_current_employer_evidence(result):
            if (local_ats and result.application_status == "open" and result.application_source
                    and same_posting(result.application_source)):
                return result.model_copy(update={"listing": current.model_copy(
                    update={"source_current_openings": True})})
            return result

        try:
            target = current.apply_url or current.source_url
            if local_ats and base.application_status == "open":
                return with_current_employer_evidence(base)
            if current.source_key.startswith("career:") and (
                saved := self.careers.application_page(current)
            ):
                node, host = saved
                state, reason = page_evidence(node, host, title=current.job_title, now=now)
                source = current.source_url
            elif local_ats and same_posting(target):
                state, reason, source = self._destination(target, same_posting)
            elif board and target != current.source_url:
                state, reason, source = self._destination(
                    target, lambda value: bool(_listing_url(value, board, current.external_job_id, apply=True)))
            elif base.application_status == "open":
                return base
            elif board and _posting_id(board, target) == current.external_job_id:
                state, reason, source = self._destination(
                    target, lambda value: _posting_id(board, value) == current.external_job_id)
            else:
                state, reason, source = "unverified", "A listing was confirmed without employer application evidence.", current.source_url
        except (httpx.HTTPError, ValueError, etree.LxmlError):
            state, reason, source = "unverified", "The application destination could not be checked.", None
        return with_current_employer_evidence(base.model_copy(update={
            "application_status": state, "application_source": source,
            "availability": {"open": "verified_open", "closed": "unavailable", "expired": "unavailable",
                             "unverified": "uncertain"}[state], "evidence": reason}))
