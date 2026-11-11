"""Cotton Pest Early Warning & Precision Survey Planner — pipeline package.

Stage order (see `Makefile`):

    sources -> labels -> features -> models -> ops -> publish

Every stage is idempotent and writes its state before exiting.
"""

__version__ = "0.1.0"
