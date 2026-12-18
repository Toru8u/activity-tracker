"""Privacy-preserving classification and URL/app-name sanitization."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from activity_tracker.models import ReducedClassification, Rule, RulesConfig

_INTERNAL_SCHEMES = frozenset(
    {
        "about",
        "chrome",
        "chrome-extension",
        "edge",
        "brave",
        "moz-extension",
        "file",
        "data",
        "javascript",
        "view-source",
    }
)
_EXECUTABLE_SUFFIX_RE = re.compile(r"\.(exe|app|bin|appimage)$", re.IGNORECASE)
_INVISIBLE_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\u00ad\u200b-\u200d\ufeff]+")
_WHITESPACE_RE = re.compile(r"\s+")
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")


def extract_domain(url: str | None) -> str | None:
    """Extract only the lowercase hostname (without leading 'www.') from a URL.

    Returns None for empty URLs or browser-internal/local schemes so no paths,
    query parameters, or local file paths ever leak downstream.
    """
    if not url:
        return None
    raw = url.strip()
    if not raw:
        return None

    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme in _INTERNAL_SCHEMES:
        return None

    if not scheme and "://" not in raw:
        # Handle bare hostnames/paths like "youtube.com/watch?v=..."
        if raw.startswith("/") or raw.startswith("\\"):
            return None
        parsed = urlparse(f"https://{raw}")
    elif not parsed.hostname:
        return None

    hostname = parsed.hostname
    if not hostname:
        return None

    hostname = hostname.strip(".").lower()
    if hostname.startswith("www."):
        hostname = hostname[4:]
    return hostname or None


def sanitize_app_name(app_name: str | None) -> str:
    """Reduce a raw app identifier/path to a clean, bounded binary/app name."""
    if not app_name:
        return ""
    cleaned = _INVISIBLE_CHARS_RE.sub("", app_name).strip()
    if not cleaned:
        return ""
    # Strip any directory prefix across Unix and Windows separators.
    cleaned = re.split(r"[/\\]", cleaned)[-1]
    cleaned = _EXECUTABLE_SUFFIX_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned[:64]


@dataclass(frozen=True)
class _CompiledRule:
    rule: Rule
    domain_re: re.Pattern[str] | None
    app_re: re.Pattern[str] | None
    title_re: re.Pattern[str] | None


class PrivacyReducer:
    """Evaluates rules in RAM and drops all raw URLs and window titles."""

    def __init__(self, rules_config: RulesConfig) -> None:
        self._config = rules_config
        self._browsers = {b.strip().lower() for b in rules_config.browsers if b.strip()}
        self._ignore_apps = {a.strip().lower() for a in rules_config.ignore_apps if a.strip()}
        self._compiled_rules: list[_CompiledRule] = []

        for rule in rules_config.rules:
            self._compiled_rules.append(
                _CompiledRule(
                    rule=rule,
                    domain_re=self._compile(rule.match.domain_regex, rule.name, "domain_regex"),
                    app_re=self._compile(rule.match.app_regex, rule.name, "app_regex"),
                    title_re=self._compile(rule.match.title_regex, rule.name, "title_regex"),
                )
            )

    @staticmethod
    def _compile(pattern: str | None, rule_name: str, field_name: str) -> re.Pattern[str] | None:
        if pattern is None:
            return None
        try:
            return re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"Invalid {field_name} in rule {rule_name!r}: {exc}") from exc

    def detect_browser_token(self, name: str | None) -> str | None:
        """Return matching browser token from an app name or bucket id, if any."""
        if not name or not self._browsers:
            return None
        sanitized = sanitize_app_name(name).lower()
        tokens = [tok for tok in _TOKEN_SPLIT_RE.split(sanitized) if tok]
        for tok in tokens:
            if tok in self._browsers:
                return tok
        # Fallback for concatenated names like "googlechrome" or "microsoftedge"
        for browser in sorted(self._browsers, key=len, reverse=True):
            if len(browser) >= 4 and browser in sanitized:
                return browser
        return None

    def is_browser(self, window_app: str | None) -> bool:
        """Check whether the active window belongs to a configured browser."""
        return self.detect_browser_token(window_app) is not None

    def is_ignored_app(self, window_app: str | None) -> bool:
        """Check whether the window belongs to an ignored lockscreen/system app."""
        if not window_app or not self._ignore_apps:
            return False
        sanitized = sanitize_app_name(window_app).lower()
        if not sanitized:
            return False
        if sanitized in self._ignore_apps:
            return True
        tokens = [tok for tok in _TOKEN_SPLIT_RE.split(sanitized) if tok]
        for tok in tokens:
            if tok in self._ignore_apps:
                return True
        for ign in self._ignore_apps:
            if sanitized.startswith(f"{ign}_"):
                return True
        return False

    def classify(
        self,
        window_app: str,
        window_title: str | None = None,
        url: str | None = None,
        audible: bool = False,
    ) -> ReducedClassification:
        """Classify a single point-in-time state into category & app_label only."""
        if self.is_ignored_app(window_app):
            return ReducedClassification(
                category="",
                app_label="",
                ignore_afk=False,
                is_browser=False,
                matched_rule=None,
                ignored=True,
            )

        browser = self.is_browser(window_app)
        domain = extract_domain(url)
        sanitized_app = sanitize_app_name(window_app)
        title = window_title or ""

        for compiled in self._compiled_rules:
            match = compiled.rule.match
            if match.is_browser is not None and match.is_browser != browser:
                continue
            if match.audible is not None and match.audible != audible:
                continue
            if compiled.domain_re is not None:
                if domain is None or not compiled.domain_re.search(domain):
                    continue
            if compiled.app_re is not None:
                if not (
                    compiled.app_re.search(window_app)
                    or (sanitized_app and compiled.app_re.search(sanitized_app))
                ):
                    continue
            if compiled.title_re is not None:
                if not compiled.title_re.search(title):
                    continue

            rule = compiled.rule
            if rule.use_sanitized_app_name or rule.app_label_from in (
                "clean_app",
                "rule_name_or_clean_app",
            ):
                label = sanitized_app or rule.app_label
            else:
                label = rule.app_label

            return ReducedClassification(
                category=rule.category,
                app_label=label,
                ignore_afk=rule.ignore_afk,
                is_browser=browser,
                matched_rule=rule.name,
                ignored=False,
            )

        fb = self._config.fallback
        return ReducedClassification(
            category=fb.category,
            app_label=fb.app_label,
            ignore_afk=fb.ignore_afk,
            is_browser=browser,
            matched_rule=None,
            ignored=False,
        )
