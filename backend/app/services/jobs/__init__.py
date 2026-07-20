"""Background maintenance jobs — stale-offer expiry, the cron scheduler, and the
in-process task registry that makes running jobs cancellable. Mirrors partner-recommender's
api/services/jobs package, adapted to the cascade read model (recommendations_summary).
"""
