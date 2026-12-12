-- Non-destructive initialization for fresh PostgreSQL Docker volumes.
-- Creates forge_simulator only if it does not already exist.
SELECT 'CREATE DATABASE forge_simulator'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'forge_simulator')\gexec
