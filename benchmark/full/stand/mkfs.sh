#!/bin/sh
set -eu
tar -xof guest.tar -C /mnt
rm guest.tar
cd /mnt
sh -n init
LD_LIBRARY_PATH=/mnt/usr/lib /mnt/bin/mount --help | grep -F -- --make-rshared
test "$(readlink suite)" = /mnt/suite
test -x init
test -x usr/local/bin/kind
usr/local/bin/kind version
dockerd --validate --config-file=/mnt/etc/docker/daemon.json

check_registry() {
    export REGISTRY_STORAGE_FILESYSTEM_ROOTDIRECTORY=/mnt/var/lib/docker-registry
    docker-registry serve /mnt/etc/docker-registry/config.yml &
    registry_pid=$!
    trap 'kill "$registry_pid"' EXIT
    attempt=0
    until wget -q -O /dev/null http://localhost:5000/v2/; do
        kill -0 "$registry_pid"
        attempt=$((attempt + 1))
        test "$attempt" -lt 50
        sleep 0.1
    done
    check_manifest kindest/node v1.34.0 application/vnd.docker.distribution.manifest.list.v2+json \
        7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a
    check_manifest kindest/node sha256:3229b411042d457a44ea8807e90520e4b7da8700a8617ed20f0c4cb799bebe2b \
        application/vnd.docker.distribution.manifest.v2+json 3229b411042d457a44ea8807e90520e4b7da8700a8617ed20f0c4cb799bebe2b
    check_manifest library/busybox latest application/vnd.oci.image.manifest.v1+json \
        f9007078e71733edbd64ace99a0e8bd605222ac8a106685e81f1afc0240359a6
    kill "$registry_pid"
    trap - EXIT
}

check_manifest() {
    wget -q -O manifest --header="Accept: $3" "http://localhost:5000/v2/$1/manifests/$2"
    printf '%s  manifest\n' "$4" | sha256sum -c
    rm manifest
}

check_registry
mkfs.ext4 -F -q -b 4096 -m 0 -d /mnt -E lazy_itable_init=1,lazy_journal_init=1 /rootfs.ext4 8G
e2fsck -fn /rootfs.ext4
gzip -1f /rootfs.ext4
