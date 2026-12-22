import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter, Route, Routes } from 'react-router-dom'
import { PublicLayout } from '../layouts/PublicLayout.jsx'
import { AppLayout } from '../layouts/AppLayout.jsx'
import { HomePage } from '../features/dashboard/HomePage.jsx'
import { PlaceholderPage } from '../features/dashboard/PlaceholderPage.jsx'
import { AiSettingsPage } from '../features/onboarding/AiSettingsPage.jsx'
import { LoginPage } from '../features/auth/LoginPage.jsx'
import { RegisterPage } from '../features/auth/RegisterPage.jsx'
import { AuthProvider } from '../features/auth/AuthProvider.jsx'
import { ProtectedRoute } from '../features/auth/ProtectedRoute.jsx'
import { OnboardingPage } from '../features/onboarding/OnboardingPage.jsx'
import { ReviewPage } from '../features/onboarding/ReviewPage.jsx'
import { ProfilePage } from '../features/onboarding/ProfilePage.jsx'
import { DashboardPage } from '../features/dashboard/DashboardPage.jsx'
import { RolesPage } from '../features/roles/RolesPage.jsx'
import { JobsPage } from '../features/jobs/JobsPage.jsx'
import { ApplicationsPage } from '../features/hunt/ApplicationsPage.jsx'
import { JobHuntPage } from '../features/hunt/JobHuntPage.jsx'
import { ThemeProvider } from '../hooks/useTheme.jsx'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } } })

export function App() {
  return <QueryClientProvider client={queryClient}><ThemeProvider><BrowserRouter><AuthProvider><Routes>
    <Route element={<PublicLayout />}><Route path="/" element={<HomePage />} /><Route path="/login" element={<LoginPage />} /><Route path="/register" element={<RegisterPage />} /></Route>
    <Route element={<ProtectedRoute />}><Route element={<AppLayout />}><Route path="/onboarding" element={<OnboardingPage />} /><Route path="/onboarding/review" element={<ReviewPage />} /><Route path="/dashboard" element={<DashboardPage />} /><Route path="/job-hunt" element={<JobHuntPage />} /><Route path="/applications" element={<ApplicationsPage />} /><Route path="/profile" element={<ProfilePage />} /><Route path="/settings/ai" element={<AiSettingsPage />} /><Route path="/roles" element={<RolesPage />} /><Route path="/jobs" element={<JobsPage />} /></Route>
    </Route><Route path="*" element={<PlaceholderPage title="Page not found" label="404" />} />
  </Routes></AuthProvider></BrowserRouter></ThemeProvider></QueryClientProvider>
}
