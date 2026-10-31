"""Tier 2: sandboxed Python processors (spec §11).

Agent-written Python never runs on the host, in the editz process (or the standalone binary) or in the SDK image:
only in the `editz-fx` image, under an FxProfile (no network, read-only root, non-root user, limits). This package
is the host side: the run argv and selftest (sandbox.py), the static checker (astcheck.py) and the chunked I/O
runner (runner.py). The in-container harness is container/fx/fxhost.py.
"""
