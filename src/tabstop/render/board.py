"""An escaped page made only from the cleaned board model."""

from html import escape

from tabstop.core.clock import stamp

# CSS and the CSP are protocol text, assembled without prose punctuation.
STYLE = "".join(
    (
        "body{font-family:system-ui,sans-serif",
        chr(59),
        "margin:2rem",
        chr(59),
        "color-scheme:light dark}table{border-collapse:collapse",
        chr(59),
        "width:100%}",
        "th,td{padding:.6rem",
        chr(59),
        "text-align:left",
        chr(59),
        "border:1px solid #888}",
        ".pass{color:#176a32}.fail{color:#b32424}.running{color:#225ca6}.waiting{color:#715900}",
        "@media(prefers-color-scheme:dark){.pass{color:#8ddd9d}.fail{color:#ff9696}",
        ".running{color:#9bc5ff}.waiting{color:#f3d179}}",
        "small{display:block}a{color:inherit}section{overflow-x:auto}",
    )
)


def page(model: dict) -> str:
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="refresh" content="5"><title>Tabstop board</title>',
        "<style>",
        STYLE,
        "</style></head><body><h1>Tabstop board</h1>",
        "<p>Recorded evidence for each revision. This page refreshes every 5 seconds.</p>",
    ]
    if not model["changes"]:
        parts.append("<p>No changes recorded.</p>")
    projects: dict[str, list] = {}
    for change in model["changes"]:
        projects.setdefault(change["project_id"], []).append(change)
    for changes in projects.values():
        parts += ["<section><h2>", escape(changes[0]["project"]), "</h2>"]
        note = next((c["now"] for c in changes if c["now"]), None)
        if note:
            parts += [
                "<p>",
                escape(note["text"]),
                "<small>",
                escape(note["id"]),
                " · ",
                escape(stamp(note["at"])),
                "</small></p>",
            ]
        for change in changes:
            parts += change_parts(change)
        parts.append("</section>")
    return "".join(parts) + "</body></html>"


def change_parts(change: dict) -> list[str]:
    parts = ["<h3>", escape(change["branch"]), " · ", escape(change["sha"]), "</h3>"]
    for late in change["late"]:
        parts += [
            "<p>Later result for another revision ",
            escape(late["sha"]),
            " · ",
            escape(late["gate"]),
            " ",
            escape(late["state"]),
            "</p>",
        ]
    parts.append(
        '<table><thead><tr><th scope="col">Gate</th><th scope="col">State</th>'
        '<th scope="col">Evidence</th></tr></thead><tbody>'
    )
    for gate in change["gates"]:
        state = gate["state"] or "not recorded"
        parts += [
            '<tr><th scope="row">',
            escape(gate["gate"]),
            '</th><td class="',
            escape(state, quote=True),
            '">',
            escape(state),
            "</td><td>",
        ]
        if gate["note"]:
            parts.append(escape(gate["note"]))
        if gate["link"]:
            parts += [
                ' <a rel="noreferrer" href="',
                escape(gate["link"], quote=True),
                '">Evidence link</a>',
            ]
        if gate["at"]:
            parts += ["<small>", escape(stamp(gate["at"])), "</small>"]
        parts.append("</td></tr>")
    parts.append("</tbody></table>")
    return parts
