\getenv database_name POSTGRES_DB
\getenv migration_password AJH_MIGRATION_PASSWORD
\getenv runtime_password AJH_RUNTIME_PASSWORD

CREATE ROLE ajh_migrator
    LOGIN PASSWORD :'migration_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;

CREATE ROLE ajh_runtime
    LOGIN PASSWORD :'runtime_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;

REVOKE CONNECT, TEMPORARY ON DATABASE :"database_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"database_name" TO ajh_migrator, ajh_runtime;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO ajh_migrator;
GRANT USAGE ON SCHEMA public TO ajh_runtime;

\unset database_name
\unset migration_password
\unset runtime_password
