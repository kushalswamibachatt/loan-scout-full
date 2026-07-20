"""Serve / outcome status vocabulary for ``recommendations_summary.status``.

The column is free-form TEXT, so these constants are the *agreed* values — use
them everywhere instead of raw strings. A served slot moves through this funnel as
downstream events arrive via ``POST /api/v1/admin/outcome/{mobile}``:

    SERVED  ─►  IN_PROCESS  ─►  APPROVED  ─►  DISBURSED
                            └─► REJECTED
                            └─► EXPIRED

- SERVED     : stamped when the cascade is first built (no partner outcome yet).
- IN_PROCESS : the partner journey has started and is ongoing (not yet resolved).
- APPROVED   : the partner approved the user.
- DISBURSED  : funds disbursed (a stronger success than APPROVED).
- REJECTED   : the partner rejected the user.
- EXPIRED    : the offer lapsed / the user dropped off without resolving.

Only SUCCESS statuses count as a "win" in the measurement readout; everything else
(SERVED, IN_PROCESS, REJECTED, EXPIRED) is served-but-not-won.
"""

from __future__ import annotations

# Initial state — set at build time.
SERVED = "SERVED"

# Ongoing.
IN_PROCESS = "IN_PROCESS"

# Terminal.
APPROVED = "APPROVED"
DISBURSED = "DISBURSED"
REJECTED = "REJECTED"
EXPIRED = "EXPIRED"

# Gating (not part of the outcome funnel): a served slot retracted because the user no
# longer qualifies — e.g. the pincode backfill re-checked and the partner now fails. Set
# directly on the served row so the drop takes effect immediately, regardless of whether
# the cascade kill switch/rollout would let a rebuild run. Mirrors partner-recommender
# marking a row INELIGIBLE.
INELIGIBLE = "INELIGIBLE"

# The full ordered funnel (documentation / optional validation).
ALL = [SERVED, IN_PROCESS, APPROVED, DISBURSED, REJECTED, EXPIRED]

# What the measurement readout treats as a success by default. Callers can widen
# this per request (e.g. ["APPROVED", "DISBURSED"]) via the endpoint's query param.
DEFAULT_SUCCESS = [APPROVED]

# Statuses hidden from the serve read (dead slots). Everything else — SERVED, IN_PROCESS,
# APPROVED, DISBURSED — is still shown to the user. This mirrors partner-recommender serving
# only ACTIVE rows: once a slot is REJECTED (partner said no), EXPIRED (offer lapsed / the
# stale-expiry sweep aged it out) or INELIGIBLE (pincode/gating retraction) it drops out of
# the served list, and the user falls back to the remaining live partners — or to the
# no-source set if none remain.
HIDDEN_FROM_SERVE = [REJECTED, EXPIRED, INELIGIBLE]
