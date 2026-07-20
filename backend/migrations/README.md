# Alembic migrations (optional)

This sample uses a hand-written SQL script in `scripts/init_schema.sql`, matching
the partner-recommender approach for explicit schema control.

For greenfield services that want Flyway/Liquibase-style auto-migrations:

```bash
pip install alembic sqlalchemy asyncpg
alembic init migrations
```

Then point Alembic at your SQLAlchemy models and generate revisions with
`alembic revision --autogenerate`.
