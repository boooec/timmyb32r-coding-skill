import hashlib
import io
import ipaddress
import json
from pathlib import Path
import tarfile


NODE = "sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a"
BUSYBOX = "sha256:f9007078e71733edbd64ace99a0e8bd605222ac8a106685e81f1afc0240359a6"
REGISTRY = Path("var/lib/docker-registry/docker/registry/v2")


def add_file(root, name, content, mode=0o644):
    entry = tarfile.TarInfo(str(name))
    entry.size = len(content)
    entry.mode = mode
    root.addfile(entry, io.BytesIO(content))


def copy_base(root):
    generated = {
        "dev/console", "etc/apk/repositories", "etc/hostname", "etc/hosts",
        "etc/resolv.conf", "etc/docker-registry/config.yml",
    }
    with tarfile.open("base.tar") as alpine:
        for member in alpine:
            if member.name in generated or member.name.startswith("boot/"):
                continue
            if not (member.isdir() or member.isfile() or member.issym()):
                raise ValueError(f"Unexpected base file {member.name}")
            if member.name == "bin/mount":
                member.mode = 0o755
            root.addfile(member, alpine.extractfile(member) if member.isfile() else None)

    loopback = ipaddress.IPv4Address(0x7F000001)
    add_file(root, "etc/hosts", f"{loopback} localhost kind-guest\n::1 localhost\n".encode())
    add_file(root, "etc/hostname", b"kind-guest\n")
    add_file(root, "etc/resolv.conf", b"")
    daemon = {"registry-mirrors": [f"http://{loopback}:5000"], "features": {"containerd-snapshotter": True}}
    add_file(root, "etc/docker/daemon.json", json.dumps(daemon).encode())
    add_file(root, "etc/docker-registry/config.yml", Path("registry.yml").read_bytes())
    add_file(root, "init", Path("init.sh").read_bytes(), 0o755)
    add_file(root, "usr/local/bin/kind", Path("kind").read_bytes(), 0o755)
    suite = tarfile.TarInfo("suite")
    suite.type = tarfile.SYMTYPE
    suite.linkname = "/mnt/suite"
    root.addfile(suite)


def copy_blob(root, source, digest):
    algorithm, value = digest.split(":")
    if algorithm != "sha256" or len(value) != 64:
        raise ValueError(f"Unexpected digest {digest}")
    path = f"blobs/sha256/{value}"
    entry = tarfile.TarInfo(str(REGISTRY / "blobs/sha256" / value[:2] / value / "data"))
    entry.size = source.getmember(path).size
    with source.extractfile(path) as data:
        if hashlib.file_digest(data, "sha256").hexdigest() != value:
            raise ValueError(f"Corrupt blob {digest}")
        data.seek(0)
        root.addfile(entry, data)


def publish_image(root, archive, repository, tag, digest):
    # Docker's distribution registry stores each manifest and layer by digest.
    # Only the Linux arm64 platform is present in this offline registry.
    repo = REGISTRY / "repositories" / repository
    manifests = repo / "_manifests"
    with tarfile.open(archive) as source:
        current = digest
        while True:
            copy_blob(root, source, current)
            value = current.removeprefix("sha256:")
            add_file(root, manifests / "revisions/sha256" / value / "link", current.encode())
            with source.extractfile(f"blobs/sha256/{value}") as data:
                manifest = json.load(data)
            if "manifests" not in manifest:
                break
            platform = next(item for item in manifest["manifests"]
                            if item["platform"]["os"] == "linux"
                            and item["platform"]["architecture"] == "arm64")
            current = platform["digest"]

        for descriptor in [manifest["config"], *manifest["layers"]]:
            blob = descriptor["digest"]
            copy_blob(root, source, blob)
            value = blob.removeprefix("sha256:")
            add_file(root, repo / "_layers/sha256" / value / "link", blob.encode())

    tags = manifests / "tags" / tag
    add_file(root, tags / "current/link", digest.encode())
    add_file(root, tags / "index/sha256" / digest.removeprefix("sha256:") / "link", digest.encode())


def main():
    with tarfile.open("guest.tar", "w", format=tarfile.GNU_FORMAT) as root:
        copy_base(root)
        publish_image(root, "node-multi.tar", "kindest/node", "v1.34.0", NODE)
        publish_image(root, "busybox.tar", "library/busybox", "latest", BUSYBOX)


if __name__ == "__main__":
    main()
