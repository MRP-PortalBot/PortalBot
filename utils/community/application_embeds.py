"""Render a saved application using the question order of its pinned form."""
import json
from datetime import timezone

import discord


def display(value):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return ", ".join(display(item) for item in value)
    return discord.utils.escape_mentions(str(value)) if value is not None else ""


def application_embeds(record, guild, *, staff=False):
    form = json.loads(record["definition"] or "{}")
    answers = json.loads(record["answers"] or "{}")
    if not isinstance(answers, dict):
        answers = {"Original responses": answers}
    name = form.get("name") or "Realm Application"
    status = record["status"].replace("_", " ").title()
    identity = display(record.get("discord_name") or "Unknown applicant")
    details = [f"**Discord** · {identity}", f"**Status** · {status}"]
    if record.get("discord_nickname") and record["discord_nickname"] != record.get("discord_name"):
        details.insert(1, f'**Also known as** · {display(record["discord_nickname"])}')
    if record.get("discord_id"):
        details.insert(-1, f'**Discord ID** · `{record["discord_id"]}`')
    pages = []

    def page(title, description=None):
        embed = discord.Embed(title=title[:256], description=description, color=form.get("color") or discord.Color.teal())
        if not pages and guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        if stamp := record.get("submitted_at"):
            embed.timestamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
        embed.set_footer(text=f'Application #{record["id"]}')
        pages.append(embed)
        return embed

    current = page(name, "\n".join(details))
    heading = name
    used = set()

    def add(prompt, value, *, inline=False):
        nonlocal current
        value = display(value) or "No answer"
        for offset in range(0, len(value), 1024):
            chunk = value[offset:offset + 1024]
            label = (display(prompt) or "Response")[:256] if offset == 0 else "Continued"
            if len(current.fields) >= 25 or len(current) + len(label) + len(chunk) > 5750:
                current = page(f"{heading} · continued")
            current.add_field(name=label, value=chunk, inline=inline and len(value) <= 1024)

    for question in form.get("questions", ()):
        key = question["id"]
        used.add(key)
        if question["type"] == "info":
            if key in answers:
                prompt = display(question["prompt"])
                if question.get("section_heading"):
                    heading, description = prompt, None
                else:
                    first, separator, rest = prompt.partition("\n")
                    if separator and 0 < len(first.strip()) <= 80:
                        heading, description = first.strip(" #*"), rest.lstrip()
                    else:
                        heading, description = "Application information", prompt
                current = page(heading, description)
            continue
        if key in answers:
            inline = len(current.fields) < 3 and current is pages[0] and len(display(answers[key])) <= 64
            add(question["prompt"], answers[key], inline=inline)
    for key, value in answers.items():
        if key not in used and not key.startswith("!"):
            add(key.replace("_", " ").title(), value)

    if staff:
        workflow = json.loads(record["workflow"] or "{}")
        requests = answers.get("!additional_information", ())
        notes = workflow.get("notes", ())
        decisions = workflow.get("decisions", ())
        claimed = workflow.get("claimed_by")
        if requests or notes or decisions or claimed:
            heading = "Staff review history"
            current = page(heading)
            if claimed:
                add("Assigned reviewer", str(claimed))
            for item in requests:
                add("Staff request" if item["kind"] == "request" else "Applicant reply", item["text"])
            for item in notes:
                add(f'Private note · {item["actor"]}', item["text"])
            for item in decisions:
                add(item["status"].title(), item.get("reason") or "No reason supplied")
    return pages


def channel_embeds(pages):
    """Fit one Discord message. The staff command can show every page."""
    selected, size = [], 0
    for embed in pages:
        if len(selected) == 10 or size + len(embed) > 6000:
            break
        selected.append(embed)
        size += len(embed)
    return selected
