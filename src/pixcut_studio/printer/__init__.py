"""USB protocol layer for the PixCut S1.

framing, transport, orchestrator, logging_utils, svg_to_plt, cli and the
helpers in jpeg are ported from the MIT-licensed reference implementation
(Copyright (c) 2026 Dan Browder, Art Hax LLC; see LICENSE.reference).
They are compatibility critical: pacing, padding, chunking and knife-pressure
handling must not change without verification on hardware.
"""
