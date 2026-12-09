"""Daily Action List (design: fucxxx-codex-spec/designs/harness-daily.md).

Only promoted strategies, bound to their sealed batch inside a registry snapshot that the Gatekeeper `verify` has
just anchored, ever produce actions. Broker access stays read-only: the list is a local file, nothing is sent.
"""
