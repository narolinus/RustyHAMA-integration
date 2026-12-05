"""Attach one verified build to its Forgejo tag and publish the draft last."""

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path


def main() -> None:
    artifact = Path(sys.argv[1])
    tag = os.environ["FORGEJO_REF_NAME"]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag) or os.environ["FORGEJO_REF"] != f"refs/tags/{tag}":
        raise SystemExit("Expected a version tag")
    repo = os.environ["FORGEJO_REPOSITORY"]
    base = f"https://dev.spittank.org/api/v1/repos/{repo}/releases"
    data = artifact.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    notes = Path("releases") / f"{tag}.md"
    body = notes.read_text().strip() if notes.exists() else repo.split("/")[-1]
    body += f"\n\nSHA-256 (`{artifact.name}`)\n\n`{digest}`"

    def request(path="", payload=None, method=None, mime="application/json"):
        req = urllib.request.Request(
            base + path,
            data=payload,
            method=method,
            headers={"Authorization": "token " + os.environ["FORGEJO_TOKEN"], "Content-Type": mime},
        )
        with urllib.request.urlopen(req, timeout=180) as response:
            return json.load(response)

    try:
        release = request("/tags/" + tag)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        release = request(
            payload=json.dumps(
                {
                    "tag_name": tag,
                    "target_commitish": os.environ["FORGEJO_SHA"],
                    "name": f"{repo.split('/')[-1]} {tag}",
                    "body": body,
                    "draft": True,
                }
            ).encode()
        )
    path = "/" + str(release["id"])
    assets = [item for item in (release["assets"] or []) if item["name"] == artifact.name]
    if assets:
        if digest not in release["body"] or assets[0]["size"] != len(data):
            raise SystemExit("Existing asset differs. Refusing to replace it.")
    else:
        if not release["draft"]:
            raise SystemExit("Refusing to change a published release")
        boundary = uuid.uuid4().hex
        header = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="attachment"; '
            f'filename="{artifact.name}"\r\nContent-Type: application/octet-stream\r\n\r\n'
        )
        uploaded = request(
            path + "/assets?name=" + artifact.name,
            header.encode() + data + f"\r\n--{boundary}--\r\n".encode(),
            mime="multipart/form-data; boundary=" + boundary,
        )
        if uploaded["size"] != len(data):
            raise SystemExit("Incomplete upload")
    if release["draft"]:
        release = request(path, json.dumps({"draft": False, "body": body}).encode(), "PATCH")
    print(release["html_url"])


if __name__ == "__main__":
    main()
