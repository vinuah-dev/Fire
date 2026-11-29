"""
Telling a kitchen steam puff from a fire plume by how it behaves over time.

The still-image model in this package separates smoke from fog and from a hazed
lens very well, because those two veil the whole scene and smoke does not. It is
much weaker against steam — measured on the held-out split, it correctly throws
out 89% of fog and 91% of lens haze but only 64% of steam, so one steam plume in
four still reads as smoke.

That is not a tuning failure, it is the geometry. Every spatial cue that
convicts fog — no source, no boundary, contrast falling with depth — says
nothing about steam, because steam is a local buoyant plume with a source and a
boundary, exactly like smoke. What is left is the optics (steam scatters and is
bright, smoke absorbs and is warm-tinted) and those overlap.

What does not overlap is what happens next:

  steam   is condensed water. The moment it mixes with cooler room air it
          re-evaporates, so a puff rises, reaches its widest, and is gone in a
          few seconds. An autoclave or a kettle produces a *sequence* of puffs,
          each one short-lived.
  smoke   is soot that has nowhere to go. The plume keeps being fed for as long
          as the fire burns, so its area holds or grows. Smoke that shrinks back
          to nothing within seconds is not a fire.

So this module watches the total hazy area on a camera and answers one question:
is it still growing, or has it peaked and started to die?

Two things it deliberately does not do:

  * It never has an opinion until it has watched for a couple of seconds, and
    `UNKNOWN` must be treated as "no objection". A tracker that has just started
    must not be able to hold back an alarm.
  * It is only ever consulted for regions the still model was already unsure
    about. Confident smoke is confirmed on the normal persistence rule and pays
    none of this latency, because the one thing worse than a false smoke alarm
    is a slow real one.

Thresholds here are physical estimates, not fitted values — there is no labelled
hospital steam footage to fit them to. They are written to be conservative: a
plume has to have clearly collapsed before this calls it steam.
"""
from __future__ import annotations
from collections import deque

from ...settings import (STEAM_DECAY_AFTER, STEAM_DECAY_RATIO,
                         STEAM_OBSERVE_SECONDS, STEAM_WINDOW_SECONDS)

UNKNOWN = "unknown"     # not enough history — never blocks anything
STEAM = "steam"         # peaked and collapsing: a puff, not a fire
PLUME = "plume"         # holding or growing: behaves like combustion


class PlumeTracker:
    """Per-camera history of how much of the frame looks hazy.

    One tracker belongs to one camera and lives on its DetectContext, next to
    the smoke-persistence history. Sharing one between cameras would let a
    kettle on camera B talk camera A out of a fire.
    """

    def __init__(self):
        self._samples = deque(maxlen=256)      # (timestamp, area fraction)

    def reset(self):
        self._samples.clear()

    def observe(self, now: float, area_frac: float) -> None:
        """Record the total hazy area, as a fraction of the frame, at `now`.

        Call this on every detection pass, including passes with no smoke box
        at all — a zero is the most informative sample there is, because it is
        how a puff ending looks.
        """
        self._samples.append((now, max(0.0, float(area_frac))))
        cutoff = now - STEAM_WINDOW_SECONDS
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def verdict(self, now: float) -> str:
        """STEAM, PLUME or UNKNOWN for what has been seen so far."""
        if len(self._samples) < 4:
            return UNKNOWN
        span = now - self._samples[0][0]
        if span < STEAM_OBSERVE_SECONDS:
            return UNKNOWN                     # too early to have an opinion

        peak_t, peak_a = max(self._samples, key=lambda s: s[1])
        if peak_a <= 0.0:
            return UNKNOWN                     # nothing has been seen at all

        # The tail is smoothed over the most recent samples: a single dropped
        # frame or one missed detection should not read as a plume collapsing.
        tail = [a for t, a in self._samples if now - t <= 0.8]
        current = sum(tail) / len(tail) if tail else self._samples[-1][1]

        collapsed = current <= peak_a * STEAM_DECAY_RATIO
        past_peak = (now - peak_t) >= STEAM_DECAY_AFTER
        if collapsed and past_peak:
            return STEAM

        if current >= peak_a * 0.8:
            return PLUME                       # still at or near its widest

        return UNKNOWN                         # falling, but not far enough yet

    # ----------------------------------------------------------- diagnostics
    def trace(self, now: float) -> dict:
        """What the verdict was based on — for the operator, and for tests."""
        if not self._samples:
            return {"verdict": UNKNOWN, "samples": 0}
        peak_t, peak_a = max(self._samples, key=lambda s: s[1])
        return {
            "verdict": self.verdict(now),
            "samples": len(self._samples),
            "span_s": round(now - self._samples[0][0], 2),
            "peak_area": round(peak_a, 4),
            "since_peak_s": round(now - peak_t, 2),
            "current_area": round(self._samples[-1][1], 4),
        }
