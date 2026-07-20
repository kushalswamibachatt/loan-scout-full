"""
Feature builders — turn raw bureau data (soft-pull XML / scrub Mongo / legacy GCS)
into the customer-level feature master DataFrame.

CONTRACT: all three builders emit an IDENTICAL column set so every
``app/services/eligibility/*`` module and the propensity scorer are bureau-agnostic.
"""
