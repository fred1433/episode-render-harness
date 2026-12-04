"""A naive render loop, written for this exercise to carry the defects a review looks for.

It is not taken from any real codebase. Each defect is deliberate and has a test:
  - progress lives in memory, so a restart begins again at shot 1
  - every attempt gets a fresh random key, so a retry after a lost answer is a new order
  - the budget counts only results received, not orders whose answer was lost
  - the budget is checked before an order against what was already spent, not
    against what the next order will add, so the last order can cross the cap
  - a clip is 'ready' as soon as the provider says SUCCEEDED; nobody measures it
"""
import uuid

from .provider import ProviderTimeout, ResponseLost


def run_naive(provider, n_shots, kept_s, trace, cap=None):
    spent = 0.0                                  # what the loop believes it spent
    ready = {}
    for shot in range(1, n_shots + 1):           # restart = start again at shot 1
        if cap is not None and spent >= cap:     # checked on results received only
            trace("cap_block", shot, believed_spent=round(spent, 2), cap=cap)
            break
        while True:
            try:
                trace("submitting", shot, amount=provider.price(kept_s))
                res = provider.submit(uuid.uuid4().hex, shot, 1, kept_s)
                break
            except (ProviderTimeout, ResponseLost) as e:
                trace("retry_new_order", shot, reason=type(e).__name__)
                continue                         # a lost answer is simply ordered again
        spent += provider.price(kept_s)
        ready[shot] = res["clip"]                # SUCCEEDED is taken at its word
        trace("marked_ready", shot, believed_spent=round(spent, 2))
    trace("stopped", None, believed_spent=round(spent, 2), ready=len(ready))
    return ready
