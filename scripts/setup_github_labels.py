#!/usr/bin/env python3
"""Reconcile the feedback-system label catalog in the current GitHub repository."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from urllib.parse import quote

LABELS = {
    # Base labels
    "feedback": {
        "color": "1f77b4",  # Blue
        "description": "Feedback from child projects",
    },
    "auto-generated": {
        "color": "ff7f0e",  # Orange
        "description": "Auto-generated issue from feedback system",
    },
    # Category labels (from feedback_collector.py and standardized_feedback.py)
    "guardrail-violation": {
        "color": "d62728",  # Red
        "description": "Guardrail enforcement violation",
    },
    "architecture-violation": {
        "color": "9467bd",  # Purple
        "description": "Architecture or SOLID principle violation",
    },
    "template-drift": {
        "color": "8c564b",  # Brown
        "description": "Template configuration drift detected",
    },
    "update-issue": {
        "color": "e377c2",  # Pink
        "description": "Template update or migration issue",
    },
    "schema-mismatch": {
        "color": "7f7f7f",  # Gray
        "description": "Schema validation mismatch",
    },
    "performance-issue": {
        "color": "bcbd22",  # Yellow-green
        "description": "Performance degradation detected",
    },
    "documentation-gap": {
        "color": "17becf",  # Cyan
        "description": "Missing or incomplete documentation",
    },
    "operational-error": {
        "color": "ff9896",  # Light red
        "description": "Runtime operational error",
    },
    "ai-anomaly": {
        "color": "c5b0d5",  # Light purple
        "description": "AI agent anomaly detected",
    },
    "pattern-detected": {
        "color": "c49c94",  # Light brown
        "description": "Recurring pattern detected in feedback",
    },
}


class LabelError(RuntimeError):
    """Label inventory or mutation could not be verified."""


def repository_slug(value: str) -> str:
    match = re.fullmatch(
        r"(?:(?:https://|ssh://git@)github\.com/|git@github\.com:)?"
        r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)",
        value.strip(),
    )
    if not match:
        raise LabelError("expected a GitHub owner/repo or GitHub clone URL")
    owner, repo = match.groups()
    repo = repo.removesuffix(".git") if "github.com" in value else repo
    if owner in {".", ".."} or repo in {"", ".", ".."}:
        raise LabelError("invalid GitHub repository name")
    return f"{owner}/{repo}"


def resolve_repository(explicit: str, actions_repository: str, origin) -> str:
    if actions_repository:
        current = repository_slug(actions_repository)
        if explicit and repository_slug(explicit).casefold() != current.casefold():
            raise LabelError("workflow label target must match GITHUB_REPOSITORY")
        return current
    return repository_slug(explicit or origin())


def git_origin() -> str:
    result = subprocess.run(
        ["git", "config", "--get", "remote.origin.url"],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    if result.returncode:
        raise LabelError("specify --repo or configure a GitHub origin")
    return result.stdout.strip()


class GitHubLabels:
    """Transport adapter. Reconciliation only depends on inventory and upserts."""

    def __init__(self, session, repository: str, token: str):
        self.session = session
        self.endpoint = (
            f"https://api.github.com/repos/{repository_slug(repository)}/labels"
        )
        self.headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def request(self, method: str, suffix: str, expected: int, **kwargs):
        response = self.session.request(
            method,
            self.endpoint + suffix,
            headers=self.headers,
            timeout=10,
            allow_redirects=False,
            **kwargs,
        )
        if response.status_code == expected:
            return response
        detail = ""
        if response.status_code in {401, 403, 404}:
            detail = (
                " verify the job token's repository and issues: write for label writes"
            )
        raise LabelError(
            f"GitHub labels {method} returned HTTP {response.status_code}.{detail}"
        )

    def inventory(self):
        current = {}
        for page in range(1, 101):
            response = self.request(
                "GET", "", 200, params={"per_page": 100, "page": page}
            )
            rows = response.json()
            if not isinstance(rows, list):
                raise LabelError("invalid GitHub label inventory")
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                    raise LabelError("invalid GitHub label entry")
                key = row["name"].casefold()
                if key in current:
                    raise LabelError("duplicate label encountered during inventory")
                current[key] = row
            if "next" not in response.links:
                return current
        raise LabelError("label inventory exceeded pagination limit")

    def create(self, name, spec):
        self.request("POST", "", 201, json={"name": name, **spec})

    def update(self, name, spec):
        self.request("PATCH", "/" + quote(name, safe=""), 200, json=spec)


def reconcile(client, catalog=LABELS):
    summary = {"created": 0, "updated": 0, "unchanged": 0}
    current = client.inventory()
    for name, spec in catalog.items():
        existing = current.get(name.casefold())
        if existing is None:
            client.create(name, spec)
            summary["created"] += 1
        elif (
            str(existing.get("color", "")).lower() != spec["color"].lower()
            or (existing.get("description") or "") != spec["description"]
        ):
            client.update(existing["name"], spec)
            summary["updated"] += 1
        else:
            summary["unchanged"] += 1
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="", help="GitHub owner/repo or clone URL")
    parser.add_argument(
        "--github-token", default="", help="Prefer GITHUB_TOKEN in the environment"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the catalog without calling GitHub",
    )
    args = parser.parse_args(argv)
    try:
        repo = resolve_repository(
            args.repo, os.environ.get("GITHUB_REPOSITORY", ""), git_origin
        )
        print(f"Repository: {repo}")
        if args.dry_run:
            for name, label in LABELS.items():
                print(f"{name}: #{label['color']} — {label['description']}")
            return 0

        token = args.github_token or os.environ.get("GITHUB_TOKEN")
        if not token:
            raise LabelError(
                "GITHUB_TOKEN required with current-repository issues: write"
            )
        import requests

        try:
            with requests.Session() as session:
                result = reconcile(GitHubLabels(session, repo, token))
        except requests.RequestException as exc:
            raise LabelError(
                f"GitHub labels request failed ({type(exc).__name__})"
            ) from exc
        print(" ".join(f"{key}={value}" for key, value in result.items()))
        return 0
    except (
        ImportError,
        LabelError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
