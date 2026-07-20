"""Backfill utilities ported from partner-recommender's api/services/backfill + backfill
routes, adapted to the cascade read model:

- summary_migration : bulk (re)build recommendations_summary from eligibility_input — the
  cascade analogue of partner-recommender's partner_recommendations → summary migration.
- user_id_backfill   : stamp user_id onto eligibility_input.payload / recommendations_summary.meta
  from a mobile→user_id mapping CSV (cascade has no user_id column).
- pincode_backfill    : retroactively re-check pincode for a partner's eligible users and drop
  the ones that now fail (append an ineligible eligibility row + rebuild).
"""
