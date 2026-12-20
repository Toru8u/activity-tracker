"""Unit tests for URL domain extraction, app sanitization, and rule classification."""

from __future__ import annotations

from pathlib import Path

from activity_tracker.config import load_rules
from activity_tracker.reducer import PrivacyReducer, extract_domain, sanitize_app_name


def test_extract_domain_strips_www_paths_and_queries() -> None:
    assert extract_domain("https://www.youtube.com/watch?v=secret123&t=42") == "youtube.com"
    assert extract_domain("http://music.youtu.be/abc?foo=bar") == "music.youtu.be"
    assert extract_domain("https://sub.example.de:8443/private/path") == "sub.example.de"
    assert extract_domain("www.google.com/search?q=sensitive") == "google.com"


def test_extract_domain_drops_internal_schemes() -> None:
    assert extract_domain("about:config") is None
    assert extract_domain("chrome://settings/passwords") is None
    assert extract_domain("moz-extension://uuid/popup.html") is None
    assert extract_domain("file:///Users/alice/secret.pdf") is None
    assert extract_domain("") is None
    assert extract_domain(None) is None


def test_sanitize_app_name() -> None:
    assert sanitize_app_name(r"C:\Program Files\Game\bg3.exe") == "bg3"
    assert sanitize_app_name("/Applications/Firefox.app") == "Firefox"
    assert sanitize_app_name("kscreenlocker_greet") == "kscreenlocker_greet"
    assert sanitize_app_name("System\u00adeinstellungen") == "Systemeinstellungen"


def test_browser_token_avoids_false_substring_match(reducer: PrivacyReducer) -> None:
    assert reducer.is_browser("Firefox.app") is True
    assert reducer.is_browser("Google Chrome") is True
    assert reducer.is_browser("msedge.exe") is True
    # "arc" must NOT falsely match "archive"
    assert reducer.is_browser("Archive Utility") is False


def test_ignored_lockscreen_apps(reducer: PrivacyReducer) -> None:
    assert reducer.is_ignored_app("loginwindow") is True
    assert reducer.is_ignored_app("LockApp.exe") is True
    assert reducer.is_ignored_app("kscreenlocker_greet") is True
    cls = reducer.classify("kscreenlocker_greet", "Locked")
    assert cls.ignored is True


def test_first_match_wins_and_privacy_fallback(reducer: PrivacyReducer) -> None:
    yt = reducer.classify(
        window_app="firefox",
        window_title="Secret Video Title",
        url="https://www.youtube.com/watch?v=secret123",
    )
    assert yt.category == "Video"
    assert yt.app_label == "YouTube"
    assert yt.is_browser is True
    assert yt.ignore_afk is False

    other_site = reducer.classify(
        window_app="firefox",
        window_title="Online Banking - Secret",
        url="https://secret-bank.de/iban/12345",
    )
    assert other_site.category == "Browsing"
    assert other_site.app_label == "Browser"

    steam_client = reducer.classify(window_app="steam.exe", window_title="Steam")
    assert steam_client.category == "Gaming-Launcher"
    assert steam_client.app_label == "Steam-Client"
    assert steam_client.ignore_afk is False

    game = reducer.classify(window_app="bg3.exe", window_title="Baldur's Gate 3")
    assert game.category == "Gaming"
    assert game.app_label == "bg3"
    assert game.ignore_afk is True

    unknown = reducer.classify(window_app="gimp", window_title="private_photo.xcf")
    assert unknown.category == "Sonstiges"
    assert unknown.app_label == "Andere App"
    assert unknown.matched_rule is None


def test_example_rules_audible_streaming_llm_home_assistant_and_system() -> None:
    example_rules = load_rules(Path(__file__).resolve().parents[1] / "rules.example.json")
    example_reducer = PrivacyReducer(example_rules)

    prime_stream = example_reducer.classify(
        window_app="Firefox",
        url="https://www.amazon.de/gp/video/detail/B00XYZ",
        audible=True,
    )
    assert prime_stream.category == "Video"
    assert prime_stream.app_label == "Streaming"

    amazon_shop = example_reducer.classify(
        window_app="Firefox",
        url="https://www.amazon.de/dp/B00XYZ",
        audible=False,
    )
    assert amazon_shop.category == "Browsing"
    assert amazon_shop.app_label == "Browser"

    gemini = example_reducer.classify(
        window_app="Firefox",
        url="https://gemini.google.com/app/12345",
        audible=False,
    )
    assert gemini.category == "Produktivität"
    assert gemini.app_label == "KI / LLM"

    ha = example_reducer.classify(window_app="Home Assistant", window_title="Dashboard")
    assert ha.category == "Produktivität"
    assert ha.app_label == "Home Assistant"

    finder = example_reducer.classify(window_app="Finder", window_title="Downloads")
    assert finder.category == "System"
    assert finder.app_label == "System"

    settings = example_reducer.classify(
        window_app="System\u00adeinstellungen", window_title="Datenschutz"
    )
    assert settings.category == "System"
    assert settings.app_label == "System"

    gh = example_reducer.classify(
        window_app="Firefox",
        url="https://github.com/Toru8u/activity-tracker/settings",
    )
    assert gh.category == "Entwicklung"
    assert gh.app_label == "GitHub / Dev-Web"

    rpg_pages = example_reducer.classify(
        window_app="Firefox",
        url="https://toru8u.github.io/docs/",
    )
    assert rpg_pages.category == "Unterhaltung"
    assert rpg_pages.app_label == "RPG / Gaming"

    gh_pages = example_reducer.classify(
        window_app="Firefox",
        url="https://other-project.github.io/docs/",
    )
    assert gh_pages.category == "Entwicklung"
    assert gh_pages.app_label == "GitHub / Dev-Web"

    flet_app = example_reducer.classify(window_app="Flet", window_title="Preview")
    assert flet_app.category == "Entwicklung"
    assert flet_app.app_label == "Dev-Tools"

    threema = example_reducer.classify(window_app="Threema Beta", window_title="Chat")
    assert threema.category == "Kommunikation"
    assert threema.app_label == "Messaging/Mail"

    bitwarden = example_reducer.classify(window_app="Bitwarden", window_title="Vault")
    assert bitwarden.category == "System"
    assert bitwarden.app_label == "System"

    sec_agent = example_reducer.classify(window_app="SecurityAgent", window_title="")
    assert sec_agent.category == "System"
    assert sec_agent.app_label == "System"

    vorschau = example_reducer.classify(window_app="Vorschau", window_title="Rechnung.pdf")
    assert vorschau.category == "Produktivität"
    assert vorschau.app_label == "Dokumente"

    for sys_app in ("UserNotificationCenter", "Archivierungsprogramm", "CoreServicesUIAgent"):
        res = example_reducer.classify(window_app=sys_app, window_title="")
        assert res.category == "System"
        assert res.app_label == "System"

    avr = example_reducer.classify(window_app="AVR Remote", window_title="")
    assert avr.category == "Unterhaltung"
    assert avr.app_label == "AVR Remote"

    jitsi = example_reducer.classify(
        window_app="Firefox",
        url="https://meet.ffmuc.net/room",
    )
    assert jitsi.category == "Kommunikation"
    assert jitsi.app_label == "Videocall"
    assert jitsi.ignore_afk is True

    cal = example_reducer.classify(
        window_app="Firefox",
        url="https://kalender.digital/abc",
    )
    assert cal.category == "Produktivität"
    assert cal.app_label == "Kalender"


def test_example_rules_new_app_mappings() -> None:
    example_rules = load_rules(Path(__file__).resolve().parents[1] / "rules.example.json")
    example_reducer = PrivacyReducer(example_rules)

    sublime = example_reducer.classify(window_app="Sublime Text", window_title="notes.txt")
    assert sublime.category == "Entwicklung"
    assert sublime.app_label == "Dev-Tools"

    for comm_app in ("Tuta", "Nachrichten"):
        res = example_reducer.classify(window_app=comm_app, window_title="Chat")
        assert res.category == "Kommunikation"
        assert res.app_label == "Messaging/Mail"

    for epic_app in ("Epic Games Launcher", "EpicGamesLauncher.exe"):
        res = example_reducer.classify(window_app=epic_app, window_title="Store")
        assert res.category == "Gaming-Launcher"
        assert res.app_label == "Epic-Client"
        assert res.ignore_afk is False

    podcasts = example_reducer.classify(window_app="Podcasts", window_title="Episode")
    assert podcasts.category == "Unterhaltung"
    assert podcasts.app_label == "Podcasts"

    for task_app in ("Einkaufsliste", "Todoist"):
        res = example_reducer.classify(window_app=task_app, window_title="Liste")
        assert res.category == "Produktivität"
        assert res.app_label == "Aufgaben & Listen"

    textedit = example_reducer.classify(window_app="TextEdit", window_title="Entwurf.txt")
    assert textedit.category == "Produktivität"
    assert textedit.app_label == "Notizen"

    anki = example_reducer.classify(window_app="Anki", window_title="Deck")
    assert anki.category == "Produktivität"
    assert anki.app_label == "Lernen"

    banking = example_reducer.classify(window_app="Banking", window_title="Konto")
    assert banking.category == "Sonstiges"
    assert banking.app_label == "Andere App"
    assert banking.matched_rule is None

    for sys_app in ("Bildschirmfoto", "coreautha"):
        res = example_reducer.classify(window_app=sys_app, window_title="")
        assert res.category == "System"
        assert res.app_label == "System"

    craft = example_reducer.classify(window_app="Craft Anything", window_title="Doc")
    assert craft.category == "Sonstiges"
    assert craft.app_label == "Andere App"
    assert craft.matched_rule is None
