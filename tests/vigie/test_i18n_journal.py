"""The HA layer's notifications (core/lang/journal.py): French (the default), English for "en".

The HA layer has no unit tests, so these pin the templates it fills (journal.py, cloud.py, drill.py,
vigie.py, incident.py) against the literal French wording."""

from vigie_core.lang import tr


def visit_notice(lang: str, source: str) -> tuple[str, str]:
    """As journal.py's _visit_told builds it, for a visit that lasts while someone moves."""
    return (tr(lang, "journal.mode_title_visitor"),
            tr(lang, "journal.mode_body", end=tr(lang, "journal.visit_until_activity", minutes=20), source=f" ({source})" if source else "",
               what=tr(lang, "journal.mode_what_visitor")))


def test_visit_notice():
    title, body = visit_notice("en", tr("en", "journal.source_card_named", name="Alex"))
    assert title == "👋 Visit" and body.startswith("While someone moves (ends 20 min after the last movement) (NFC card, Alex). The alarm stays armed, with no sound or light. ")
    title, body = visit_notice("fr", "")
    assert title == "👋 Visite" and body.startswith("Tant que quelqu'un bouge (fin 20 min après le dernier mouvement). L'alarme reste armée, sans bruit ni lumière. ")


def test_drive_and_drill_french_unchanged():
    failed, files, err = ["/media/a/b.jpg"], ["x", "y", "z"], "HTTP 500"
    assert tr("fr", "journal.drive_upload_failed", failed=len(failed), total=len(files), file="b.jpg", error=err) == (
        f"{len(failed)}/{len(files)} fichier(s) non envoyé(s), par ex. " f"b.jpg : {err}")
    assert tr("fr", "journal.drive_test_failed", error=err) == (
        f"Les preuves d'une intrusion ne seraient pas sauvegardées : {err}")
    minutes = 3
    assert tr("fr", "journal.drill_start", minutes=minutes) == (
        f"Une alarme en absence pendant {minutes} min, l'alarme réelle restant désarmée : "
        "captures, vérifications et résumés comme en vrai, avec le bruit choisi pour le mode test ; "
        "volets et lumières retenus ; WhatsApp vers votre chat de test seulement.")
    mins, d = 2.345, {"incident": "drill_20261208_101500"}
    assert tr("fr", "journal.drill_over", reason="time up", minutes=mins, incident=d.get("incident")) == (
        f"time up · {mins:.1f} min · dossier {d.get('incident')}")
    assert tr("fr", "journal.armed_away_delay", delay=int(30.0)) == "Armée en absence (sortie : 30 s)."
    assert tr("fr", "journal.summary_title", label="cambriolage probable", likelihood=0.83) == (
        "🧠 Résumé — cambriolage probable (83%)")


def test_drive_and_drill_english():
    assert tr("en", "journal.drive_upload_failed", failed=1, total=3, file="b.jpg", error="HTTP 500") == (
        "1/3 file(s) not uploaded, e.g. b.jpg: HTTP 500")
    assert tr("en", "journal.drill_over", reason="time up", minutes=2.345, incident=None) == (
        "time up · 2.3 min · folder None")
    assert tr("en", "journal.armed_away_delay", delay=30) == "Armed away (exit delay: 30 s)."
    assert tr("en", "journal.summary_title", label="likely burglary", likelihood=0.83) == (
        "🧠 Summary — likely burglary (83%)")
