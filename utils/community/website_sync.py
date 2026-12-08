"""Plan and publish a single Git commit per feature without replacing unrelated site data."""
import base64
from hashlib import sha256
from html import escape
import json
import re


MANAGED = re.compile(r"\n// BEGIN PORTALBOT MARKERS\n.*?// END PORTALBOT MARKERS\n", re.S)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n").encode()


def markers_script(original, records):
    source = MANAGED.sub("\n", original.decode()).rstrip() + "\n"
    if not records:
        return source.encode()
    items = []
    for record in records:
        text = "\n".join(escape(line) for line in record["text_lines"] if isinstance(line, str))
        item = {"x": float(record["x"]), "z": float(record["z"]), "text": text}
        icon = record.get("icon") or ""
        if icon.startswith("https://"):
            item["image"] = icon
        # The legacy sheets store uNmINeD presentation properties by column.
        for key, name in (("9", "textColor"), ("10", "textStrokeColor"), ("11", "textStrokeWidth"), ("12", "fontSize")):
            if key in record["style"]:
                value = record["style"][key]
                item[name] = int(value) if str(value).lstrip("-").isdigit() else value
        items.append(item)
    payload = json.dumps(items, ensure_ascii=True).replace("<", "\\u003c")
    return (source + "// BEGIN PORTALBOT MARKERS\n"
            + f"UnminedCustomMarkers.markers.push(...{payload});\n"
            + "UnminedCustomMarkers.isEnabled = true;\n// END PORTALBOT MARKERS\n").encode()


def guide_page(record, page):
    title = escape(page["title"])
    # Published Discord text is rendered literally and kept outside HTML.
    body = escape(page["text"])
    media = ""
    if page.get("image", "").startswith("https://"):
        media = f'<figure><img src="{escape(page["image"], quote=True)}" alt=""><figcaption>{escape(page.get("caption", ""))}</figcaption></figure>'
    if page.get("link", "").startswith("https://"):
        media += f'<p><a href="{escape(page["link"], quote=True)}">Related page</a></p>'
    return f'<section><h2>{title}</h2><pre style="white-space:pre-wrap">{body}</pre>{media}</section>'


async def plan(feature, snapshot, previous, read, prefix):
    """Merge owned records into native files and retain the new ownership index."""
    changes, owned = {}, {}
    if feature == "guides":
        index = []
        for record in snapshot:
            key = record["guide_key"]
            path = f"guide/{prefix}-{key}/index.html"
            pages = "".join(guide_page(record, page) for page in record["pages"])
            title = escape(record["title"])
            changes[path] = (f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{title}</title>'
                             f'<main><h1>{title}</h1>{pages}</main></html>\n').encode()
            owned[path] = True
            index.append(f'<li><a href="../{prefix}-{key}/">{title}</a></li>')
        if index:
            path = f"guide/{prefix}/index.html"
            changes[path] = ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Community guides</title>'
                             '<main><h1>Community guides</h1><ul>' + "".join(index) + '</ul></main></html>\n').encode()
            owned[path] = True
        for path in previous.keys() - owned.keys():
            if (path.startswith(f"guide/{prefix}-") or path == f"guide/{prefix}/index.html") and path.endswith("/index.html"):
                changes[path] = None
    elif feature == "map_markers":
        grouped = {}
        for record in snapshot:
            grouped.setdefault(record["path"], []).append(record)
        for path in sorted(grouped.keys() | previous.keys()):
            if not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)+custom\.markers\.js", path):
                raise ValueError("Invalid uNmINeD path in the ownership manifest.")
            source = await read(path)
            if not source or b"UnminedCustomMarkers" not in source:
                raise ValueError("A configured uNmINeD marker file is missing or incompatible.")
            changed = markers_script(source, grouped.get(path, []))
            if changed != source:
                changes[path] = changed
            if path in grouped:
                owned[path] = True
    else:
        grouped = {}
        for record in snapshot:
            grouped.setdefault(str(record["season"]), []).append(record)
        if grouped:
            catalog = await read("site-src/seasons.json")
            registered = {str(season["number"]) for season in json.loads(catalog)["seasons"] if season.get("hasGallery")} if catalog else set()
            if grouped.keys() - registered:
                raise ValueError("Enable the selected seasons in the Beta website gallery catalog first.")
        for season in sorted(grouped.keys() | previous.keys()):
            if not season.isdecimal():
                raise ValueError("Invalid gallery season.")
            path = f"assets/seasons/season-{season}/gallery.json"
            source = await read(path)
            manifest = json.loads(source) if source else {"version": 1, "season": int(season), "items": []}
            if manifest["version"] != 1 or manifest["season"] != int(season):
                raise ValueError("Unexpected Coastal gallery manifest.")
            existing = {item["id"]: item for item in manifest["items"]}
            old = set(previous.get(season, ()))
            desired = set()
            for row in grouped.get(season, []):
                name = row["public_id"]
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name):
                    raise ValueError("Invalid gallery item identifier.")
                if name in existing and name not in old:
                    if existing[name].get("hash", {}).get("sha256") == row["digest"]:
                        continue
                    raise ValueError("A gallery item conflicts with historical website content.")
                base = f"/assets/seasons/season-{season}"
                ext = "png" if row["image"].startswith(b"\x89PNG") else "jpg" if row["image"].startswith(b"\xff\xd8") else "webp"
                image = f"{base}/gallery/{prefix}-{name}.{ext}"
                thumb = f"{base}/thumbnails/{prefix}-{name}.webp"
                before = existing.get(name, {})
                existing[name] = {"id": name, "season": int(season), "kind": "screenshot",
                    "image": {"path": image, "width": row["width"], "height": row["height"]},
                    "thumbnail": {"path": thumb, "width": row["thumbnail_width"], "height": row["thumbnail_height"]},
                    "alt": row["title"] or "Minecraft screenshot", "publishedOn": existing.get(name, {}).get("publishedOn") or row["day"],
                    "postedOn": row["day"], "sourceType": row["source_type"], "hash": {"sha256": row["digest"], "basis": "original"},
                    **{key: row[key] for key in ("title", "caption", "contributor") if row[key]}}
                if (before.get("hash") != existing[name]["hash"] or before.get("image") != existing[name]["image"]
                        or before.get("thumbnail") != existing[name]["thumbnail"]):
                    changes[image[1:]] = row["image"]
                    changes[thumb[1:]] = row["thumbnail"]
                desired.add(name)
            for name in old - desired:
                stale = existing.pop(name, None)
                if stale:
                    for field in ("image", "thumbnail"):
                        asset = stale[field]["path"]
                        if asset.startswith(f"/assets/seasons/season-{season}/") and asset.rsplit("/", 1)[-1].startswith(prefix + "-"):
                            changes[asset[1:]] = None
            if desired:
                owned[season] = sorted(desired)
            if list(existing.values()) != manifest["items"]:
                manifest["items"] = list(existing.values())
                changes[path] = encoded(manifest)
    return changes, owned


class GitDestination:
    def __init__(self, session, target, token, guard):
        self.session, self.target, self.guard = session, target, guard
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28"}
        self.branch = target["branch"]
        self.base = f'https://api.github.com/repos/{target["repo"]}'

    async def api(self, path, method="GET", *, missing=False, **kwargs):
        await self.guard()
        async with self.session.request(method, self.base + path, headers=self.headers, allow_redirects=False, **kwargs) as response:
            if response.status == 404 and missing:
                return None
            if response.status >= 300:
                raise OSError(f"GitHub returned HTTP {response.status}.")
            return await response.json()

    async def head(self):
        return (await self.api(f"/git/ref/heads/{self.branch}"))["object"]["sha"]

    async def read(self, path, head):
        item = await self.api("/contents/" + path, missing=True, params={"ref": head})
        return base64.b64decode(item["content"]) if item else None

    async def publish(self, head, changes, verify):
        if not changes:
            return head
        parent = await self.api(f"/git/commits/{head}")
        tree = []
        for path, data in changes.items():
            # Git stores SHA-1 blob IDs independently of encoding and path.
            previous = await self.api("/contents/" + path, missing=True, params={"ref": head})
            if data is None and previous is None:
                continue
            if data is not None:
                from hashlib import sha1
                digest = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
                if previous and previous["sha"] == digest:
                    continue
                result = await self.api("/git/blobs", "POST", json={"encoding": "base64", "content": base64.b64encode(data).decode()})
                digest = result["sha"]
            else:
                digest = None
            tree.append({"path": path, "mode": "100644", "type": "blob", "sha": digest})
        if not tree:
            return head
        result = await self.api("/git/trees", "POST", json={"base_tree": parent["tree"]["sha"], "tree": tree})
        commit = await self.api("/git/commits", "POST", json={"message": "Synchronize PortalBot website content",
                                "tree": result["sha"], "parents": [head]})
        await verify()
        await self.api(f"/git/refs/heads/{self.branch}", "PATCH", json={"sha": commit["sha"], "force": False})
        return commit["sha"]


def fingerprint(snapshot):
    def normalize(value):
        return sha256(value).hexdigest() if isinstance(value, bytes) else str(value)
    return sha256(json.dumps(snapshot, sort_keys=True, default=normalize).encode()).hexdigest()
