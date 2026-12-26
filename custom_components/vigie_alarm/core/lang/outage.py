"""Strings of the notification sent once the internet is back (core/outage.py; see lang/__init__.py)."""

FR: dict[str, str] = {
    "outage.title_going_off": "🚨 Internet revenu : l'alarme sonne chez toi",
    "outage.title_countdown": "🚨 Internet revenu : compte à rebours en cours",
    "outage.title_went_off": "🚨 Internet revenu : l'alarme s'est déclenchée",
    "outage.title_seen": "🚨 Internet revenu : quelqu'un a été vu",
    "outage.title_detections": "🌐 Internet revenu : des détections non vérifiées",
    "outage.title_nobody": "🌐 Internet revenu : personne n'a été vu",
    "outage.span": "Coupure de {start} à {end}.",
    "outage.went_off": "Alarme déclenchée à {time} : {reason}.",
    "outage.countdown": "Un compte à rebours a commencé à {time}.",
    "outage.disarmed": "Désarmée à {time} ({who}).",
    "outage.detections": "Détections : {count} ({zones}).",
    "outage.seen": "Quelqu'un vu, {zone}, {time} : {description}",
    "outage.checking": "Vérification des images en cours.",
    "outage.unchecked": "Non vérifiées : {count}.",
    "outage.nobody": "Personne sur les images.",
}

EN: dict[str, str] = {
    "outage.title_going_off": "🚨 Internet back: the alarm is going off at home",
    "outage.title_countdown": "🚨 Internet back: a countdown is running",
    "outage.title_went_off": "🚨 Internet back: the alarm went off",
    "outage.title_seen": "🚨 Internet back: someone was seen",
    "outage.title_detections": "🌐 Internet back: detections not checked",
    "outage.title_nobody": "🌐 Internet back: nobody was seen",
    "outage.span": "Down from {start} to {end}.",
    "outage.went_off": "The alarm went off at {time}: {reason}.",
    "outage.countdown": "A countdown started at {time}.",
    "outage.disarmed": "Disarmed at {time} ({who}).",
    "outage.detections": "Detections: {count} ({zones}).",
    "outage.seen": "Seen at {time}, {zone}: {description}",
    "outage.checking": "Checking the pictures.",
    "outage.unchecked": "Not checked: {count}.",
    "outage.nobody": "Nobody on the pictures.",
}
