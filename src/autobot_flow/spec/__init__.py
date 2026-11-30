"""Shared types and strict readers. Imports nothing else from the project.

``values`` holds JSON values, canonical bytes, digests, problems and budgets; ``config`` reads the
workflow configuration; ``schemas`` checks JSON Schemas offline and is the only module that may
import ``jsonschema``. Import the module you need; this package does not re-export them.
"""
