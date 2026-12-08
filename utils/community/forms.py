"""Validated form definitions and individual answers."""
from decimal import Decimal, InvalidOperation
import re

KINDS = {"short", "long", "single", "multiple", "yesno", "numeric", "info", "ack"}
KEY = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def validate_form(value):
    if not isinstance(value, dict) or not isinstance(value.get("questions"), list):
        raise ValueError("Supply a form object with a questions list.")
    title = value.get("name")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100:
        raise ValueError("Set a form name of 1–100 characters.")
    description = value.get("description", "")
    if not isinstance(description, str) or len(description) > 1000:
        raise ValueError("Use a description of at most 1,000 characters.")
    if not 1 <= len(value["questions"]) <= 40:
        raise ValueError("Use 1–40 questions.")
    questions, found = [], set()
    for raw in value["questions"]:
        if not isinstance(raw, dict):
            raise ValueError("Each question needs an ID, prompt, and type.")
        key, label, kind = raw.get("id"), raw.get("prompt"), raw.get("type")
        if (not isinstance(key, str) or not KEY.fullmatch(key) or key in found
                or not isinstance(label, str) or not 1 <= len(label) <= 1000 or not isinstance(kind, str) or kind not in KINDS):
            raise ValueError("Question IDs must be unique and each prompt and type must be valid.")
        question = {"id": key, "prompt": label, "type": kind, "required": raw.get("required", True) is True}
        if kind == "info" and raw.get("section_heading") is True:
            question["section_heading"] = True
        if kind in {"short", "long"}:
            limit = 2000 if kind == "long" else 200
            minimum, maximum = raw.get("min_length", 1), raw.get("max_length", limit)
            if type(minimum) is not int or type(maximum) is not int or not 1 <= minimum <= maximum <= limit:
                raise ValueError("Question length limits are invalid.")
            question.update(min_length=minimum, max_length=maximum)
        if kind in {"single", "multiple"}:
            options = raw.get("options")
            if (not isinstance(options, list) or not 1 <= len(options) <= 25
                    or any(not isinstance(item, str) or not 1 <= len(item) <= 80 for item in options)
                    or len(set(options)) != len(options)):
                raise ValueError("Choice questions need 1–25 unique options.")
            question["options"] = options
        if "when" in raw:
            rule = raw["when"]
            if not isinstance(rule, dict) or rule.get("id") not in found or "equals" not in rule:
                raise ValueError("Conditional questions must reference an earlier question.")
            question["when"] = {"id": rule["id"], "equals": rule["equals"]}
        found.add(key)
        questions.append(question)
    membership = value.get("membership", "any")
    if membership not in ("any", "member", "nonmember"):
        raise ValueError("Choose any, member, or nonmember eligibility.")
    cooldown = value.get("cooldown_hours", 0)
    if type(cooldown) is not int or not 0 <= cooldown <= 8760:
        raise ValueError("Use a cooldown of 0–8760 hours.")
    roles = {}
    for field in ("required_roles", "excluded_roles"):
        ids = value.get(field, [])
        if not isinstance(ids, list) or len(ids) > 25 or any(
                type(role) is not int or not 0 < role < 2**64 for role in ids):
            raise ValueError("Use up to 25 numeric Discord role IDs per eligibility list.")
        roles[field] = sorted(set(ids))
    if set(roles["required_roles"]) & set(roles["excluded_roles"]):
        raise ValueError("An eligibility role cannot be both required and excluded.")
    if membership == "nonmember" and roles["required_roles"]:
        raise ValueError("A nonmember application cannot require a community role.")
    for field in ("reviewer_roles", "award_roles", "remove_roles"):
        ids = value.get(field, [])
        if not isinstance(ids, list) or len(ids) > 25 or any(
                type(role) is not int or not 0 < role < 2**64 for role in ids):
            raise ValueError(f"Use up to 25 Discord role IDs for {field.replace('_', ' ')}.")
        roles[field] = sorted(set(ids))
    if set(roles["award_roles"]) & set(roles["remove_roles"]):
        raise ValueError("An onboarding role cannot be both awarded and removed.")
    options = {}
    for field, choices, default in (
        ("automation", ("manual", "accept_eligible"), "manual"),
        ("invite_mode", ("none", "existing", "generated"), "none"),
    ):
        options[field] = value.get(field, default)
        if options[field] not in choices:
            raise ValueError(f"Choose {' or '.join(choices)} for {field.replace('_', ' ')}.")
    for field in ("review_channel", "invite_channel"):
        channel = value.get(field)
        if channel is not None and (type(channel) is not int or not 0 < channel < 2**64):
            raise ValueError(f"Set a numeric Discord channel ID for {field.replace('_', ' ')}.")
        options[field] = channel
    invite = value.get("invite_url", "")
    if not isinstance(invite, str) or (invite and not re.fullmatch(r"https://(?:discord\.gg/|discord\.com/invite/)[A-Za-z0-9-]{2,32}", invite)):
        raise ValueError("Use an HTTPS Discord invitation URL.")
    options["invite_url"] = invite
    color = value.get("color")
    if color is not None and (type(color) is not int or not 0 <= color <= 0xFFFFFF):
        raise ValueError("Set a decimal RGB color between 0 and 16777215.")
    options["color"] = color
    options["autofill"] = value.get("autofill") is True
    for field in ("draft_expiration_hours", "draft_reminder_hours", "review_reminder_hours", "information_reminder_hours"):
        interval = value.get(field, 0)
        if type(interval) is not int or not 0 <= interval <= 8760:
            raise ValueError("Use 0 to disable application automation intervals or 1–8760 hours.")
        options[field] = interval
    for field, minimum, maximum, default in (
        ("invite_seconds", 60, 604800, 86400), ("invite_uses", 1, 100, 1),
    ):
        number = value.get(field, default)
        if type(number) is not int or not minimum <= number <= maximum:
            raise ValueError(f"{field.replace('_', ' ').title()} must be between {minimum} and {maximum}.")
        options[field] = number
    for field in ("submitted_message", "accepted_message", "declined_message", "information_message"):
        template = value.get(field, "")
        if not isinstance(template, str) or len(template) > 1000:
            raise ValueError("Notification templates may use up to 1,000 characters.")
        options[field] = template
    for field in ("required_guides", "onboarding_guides"):
        keys = value.get(field, [])
        if not isinstance(keys, list) or len(keys) > 10 or any(
                not isinstance(key, str) or not KEY.fullmatch(key) for key in keys):
            raise ValueError("Enter up to ten guide keys for each requirement.")
        options[field] = list(dict.fromkeys(keys))
    return {"name": title.strip(), "description": description, "questions": questions,
            "membership": membership, "verified": value.get("verified") is True, "cooldown_hours": cooldown,
            **roles, **options}


def ready_to_publish(form):
    if form["invite_mode"] == "existing" and not form["invite_url"]:
        raise ValueError("Set an existing invitation URL before publishing.")
    if form["invite_mode"] == "generated" and not form["invite_channel"]:
        raise ValueError("Set an invitation channel before publishing.")


def visible(question, answers):
    rule = question.get("when")
    return not rule or answers.get(rule["id"]) == rule["equals"]


def answer_value(question, value):
    kind = question["type"]
    if kind in {"info", "ack"}:
        if value is not True:
            raise ValueError("Confirm the information page first.")
        return True
    if kind == "multiple":
        if (not isinstance(value, list) or not value or any(not isinstance(v, str) or v not in question["options"] for v in value)
                or len(set(value)) != len(value)):
            raise ValueError("Choose one or more listed options.")
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Enter an answer.")
    value = value.strip()
    if kind == "single" and value not in question["options"]:
        raise ValueError("Choose a listed option.")
    if kind == "yesno" and value not in {"Yes", "No"}:
        raise ValueError("Choose Yes or No.")
    if kind == "numeric":
        try:
            number = Decimal(value)
        except InvalidOperation:
            raise ValueError("Enter a valid number.") from None
        if not number.is_finite() or abs(number) > Decimal("1000000000000"):
            raise ValueError("Enter a finite number within the supported range.")
    if not question.get("min_length", 1) <= len(value) <= question.get("max_length", 200):
        raise ValueError("The answer is outside the configured length limits.")
    return value



def starter_templates():
    prompts = {
        "Realm Membership": ("gamertag", "What is your Minecraft gamertag?"),
        "Staff Application": ("experience", "What relevant community experience do you have?"),
        "Builder Application": ("builds", "What do you enjoy building?"),
        "Event Registration": ("availability", "When are you available to participate?"),
        "Blank Application": ("question", "Replace this prompt."),
    }
    for name, (key, prompt) in prompts.items():
        yield name, {"name": name, "questions": [{"id": key, "prompt": prompt, "type": "long",
                                                  "required": True}]}
