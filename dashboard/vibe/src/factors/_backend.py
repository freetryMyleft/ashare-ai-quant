"""Local NumPy-only backend. Avoid Vibe's application configuration imports."""
from numpy.lib.stride_tricks import sliding_window_view

bn = None
HAS_BOTTLENECK = False
