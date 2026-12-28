#!/bin/sh
set -eu
export PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export HOME=/root KUBECONFIG=/run/kubeconfig KIND_EXPERIMENTAL_PROVIDER=docker
result=boot_exit

finish() {
    status=$?
    trap - EXIT
    printf '\n%s=%s\n' "$result" "$status"
    sync
    poweroff -f
}
trap finish EXIT

wait_ready() {
    pid=$1
    shift
    attempts=0
    until "$@" >/dev/null 2>&1; do
        kill -0 "$pid"
        attempts=$((attempts + 1))
        if [ "$attempts" -ge 120 ]; then
            echo "Timed out waiting for $1" >&2
            return 1
        fi
        sleep 0.25
    done
}

start_docker() {
    /bin/mount --make-rshared /
    mount -t tmpfs -o mode=0755 tmpfs /run
    mount -t cgroup2 none /sys/fs/cgroup
    echo '+cpu +cpuset +memory +io +pids' > /sys/fs/cgroup/cgroup.subtree_control
    hostname kind-guest
    ip link set lo up
    modprobe -a overlay br_netfilter veth ip_tables ip6_tables iptable_nat ip6table_nat
    sysctl -w net.ipv4.ip_forward=1 net.ipv6.conf.all.forwarding=1
    dockerd --config-file=/etc/docker/daemon.json &
    wait_ready "$!" docker info
    docker version
    kind version
}

prepare_registry() {
    docker-registry serve /etc/docker-registry/config.yml &
    wait_ready "$!" wget -q -O /dev/null http://localhost:5000/v2/
    image=kindest/node@sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a
    docker pull "$image"
    docker inspect --type=image "$image" >/dev/null
}

# Kind creates the node inside the original test. Configure the node's registry
# before the test asks Kubernetes to pull the untagged BusyBox image.
configure_registry() {
    while :; do
        node=$(docker ps -q --filter label=io.x-k8s.kind.role=control-plane)
        if [ -n "$node" ]; then
            break
        fi
        sleep 0.25
    done
    gateway=$(docker inspect -f '{{(index .NetworkSettings.Networks "kind").Gateway}}' "$node")
    test -n "$gateway"
    directory=/etc/containerd/certs.d/docker.io
    docker exec "$node" mkdir -p "$directory"
    printf 'server = "http://%s:5000"\n' "$gateway" | docker exec -i "$node" tee "$directory/hosts.toml"
    # The node ships a v2 TOML file. Enable the registry directory in the
    # CRI plugin and reload it before Kubernetes requests its first workload.
    printf '\n[plugins."io.containerd.grpc.v1.cri".registry]\n  config_path = "/etc/containerd/certs.d"\n' |
        docker exec -i "$node" sh -ec 'cat >> /etc/containerd/config.toml'
    docker exec "$node" timeout 30 sh -ec '
        until systemctl is-active --quiet containerd; do
            sleep 0.25
        done
        systemctl restart containerd
    '
    echo 'Node registry configured'
}

start_docker
if [ ! -b /dev/vdb ]; then
    exit 0
fi

mount -t ext4 -o ro,nosuid,nodev /dev/vdb /mnt
test -x /suite
prepare_registry
configure_registry &
result=suite_exit
TEST_KUBERNETES_INTEGRATION=1 /suite -test.run='^TestIntegration_RunPod$' -test.v -test.count=1 -test.timeout=900s
