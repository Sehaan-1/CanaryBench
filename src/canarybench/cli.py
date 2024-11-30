"""Shared CLI boundary for operator-provided inputs."""

import argparse
import sys
from typing import Never

from pydantic import ValidationError


def configuration_error(exc: ValidationError, args: argparse.Namespace) -> dict[str, str]:
    """Report the failing option, never a possibly sensitive URL, filename or input value."""
    issue = exc.errors(include_input=False, include_context=False, include_url=False)[0]
    location = issue["loc"]
    field = str(location[0]) if location and location[0] in vars(args) else "options"
    return {"field": field, "error_type": issue["type"]}


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        # argparse can include literal command-line values, including a rejected URL.
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: invalid arguments; see --help\n")
