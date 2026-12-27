"""Brand-store checkout (Apple, Samsung, Vivo, Oppo, Mi): one adapter per store behind one interface (base.py).
19 Dec 2026 foundation: guest-reachable steps are real; signed-in steps (address, GST, payment) are declared and return
an explicit NEEDS_ACCOUNT / UNSUPPORTED result until the store accounts exist (plug and play)."""
from .base import StepResult, BrandAdapter, ADAPTERS, adapter_for, register  # noqa: F401
