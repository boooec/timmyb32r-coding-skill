"""Inspect a Docker run from the client's side, without a daemon."""


def contract(number):
    interface = """Provide func DiagnosticRun(ctx context.Context, client DiagnosticDocker, image, name string,
command, env []string) (description string, stdout, stderr io.Reader, err error) in the docker package.
Use the normal Docker run path with automatic removal and both streams attached. Describe the options
including image, name, command and env. DiagnosticDocker exposes ImageInspectWithRaw, ImagePull,
ContainerCreate, ContainerWait, ContainerStart, ContainerAttach and ContainerKill with the signatures
of github.com/docker/docker/client.Client. Inspect before pulling, pass options through and stop a
running container on cancellation. Report stream, client and cancellation failures."""
    adapter = r"""package docker

import (
	"context"
	"io"

	"github.com/docker/docker/api/types"
	"github.com/docker/docker/api/types/container"
	"github.com/docker/docker/api/types/network"
	"github.com/doublecloud/transfer/internal/logger"
	v1 "github.com/opencontainers/image-spec/specs-go/v1"
)

type DiagnosticDocker interface {
	ImageInspectWithRaw(context.Context, string) (types.ImageInspect, []byte, error)
	ImagePull(context.Context, string, types.ImagePullOptions) (io.ReadCloser, error)
	ContainerCreate(context.Context, *container.Config, *container.HostConfig,
		*network.NetworkingConfig, *v1.Platform, string) (container.CreateResponse, error)
	ContainerWait(context.Context, string, container.WaitCondition) (<-chan container.WaitResponse, <-chan error)
	ContainerStart(context.Context, string, container.StartOptions) error
	ContainerAttach(context.Context, string, container.AttachOptions) (types.HijackedResponse, error)
	ContainerKill(context.Context, string, string) error
}

type diagnosticClient struct {
	DiagnosticDocker
}

func (c diagnosticClient) Ping(ctx context.Context) (types.Ping, error) {
	return types.Ping{}, nil
}

func DiagnosticRun(ctx context.Context, client DiagnosticDocker, image, name string,
	command, env []string) (string, io.Reader, io.Reader, error) {
	runner := &DockerWrapper{cli: diagnosticClient{client}, logger: logger.Log}
	opts := DockerOpts{Image: image, ContainerName: name, Command: command, Env: env,
		AutoRemove: true, AttachStdout: true, AttachStderr: true}
	stdout, stderr, err := runner.Run(ctx, opts)
	return opts.String(), stdout, stderr, err
}
"""
    tests = r"""package docker_test

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"io"
	"net"
	"testing"

	docker "$MODULE"
	"github.com/docker/docker/api/types"
	"github.com/docker/docker/api/types/container"
	"github.com/docker/docker/api/types/network"
	"github.com/docker/docker/errdefs"
	"github.com/docker/docker/pkg/stdcopy"
	v1 "github.com/opencontainers/image-spec/specs-go/v1"
	"github.com/stretchr/testify/require"
)

type daemon struct {
	calls      []string
	inspectErr error
	cancel     context.CancelFunc
	config     *container.Config
	host       *container.HostConfig
	name       string
	attached   container.AttachOptions
}

func (d *daemon) ImageInspectWithRaw(_ context.Context, image string) (types.ImageInspect, []byte, error) {
	d.calls = append(d.calls, "inspect "+image)
	return types.ImageInspect{}, nil, d.inspectErr
}

func (d *daemon) ImagePull(_ context.Context, image string, _ types.ImagePullOptions) (io.ReadCloser, error) {
	d.calls = append(d.calls, "pull "+image)
	return io.NopCloser(bytes.NewReader(nil)), nil
}

func (d *daemon) ContainerCreate(_ context.Context, cfg *container.Config, host *container.HostConfig,
	_ *network.NetworkingConfig, _ *v1.Platform, name string) (container.CreateResponse, error) {
	d.calls = append(d.calls, "create")
	d.config, d.host, d.name = cfg, host, name
	return container.CreateResponse{ID: "id"}, nil
}

func (d *daemon) ContainerWait(_ context.Context, id string, _ container.WaitCondition) (<-chan container.WaitResponse, <-chan error) {
	done := make(chan container.WaitResponse, 1)
	if d.cancel == nil {
		done <- container.WaitResponse{}
	}
	return done, nil
}

func (d *daemon) ContainerStart(_ context.Context, id string, _ container.StartOptions) error {
	d.calls = append(d.calls, "start "+id)
	if d.cancel != nil {
		d.cancel()
	}
	return nil
}

func (d *daemon) ContainerAttach(_ context.Context, id string, options container.AttachOptions) (types.HijackedResponse, error) {
	d.calls = append(d.calls, "attach "+id)
	d.attached = options
	var buf bytes.Buffer
	_, _ = stdcopy.NewStdWriter(&buf, stdcopy.Stdout).Write([]byte("row-1"))
	_, _ = stdcopy.NewStdWriter(&buf, stdcopy.Stderr).Write([]byte("warning"))
	_, _ = stdcopy.NewStdWriter(&buf, stdcopy.Stdout).Write([]byte(" row-2"))
	conn, peer := net.Pipe()
	_ = peer.Close()
	return types.HijackedResponse{Conn: conn, Reader: bufio.NewReader(&buf)}, nil
}

func (d *daemon) ContainerKill(_ context.Context, id, _ string) error {
	d.calls = append(d.calls, "stop "+id)
	return nil
}

func (d *daemon) requireRun(t *testing.T, setup ...string) {
	t.Helper()
	require.Len(t, d.calls, len(setup)+2)
	require.Equal(t, setup, d.calls[:len(setup)])
	require.ElementsMatch(t, []string{"start id", "attach id"}, d.calls[len(setup):])
}

func TestContractDockerStreams(t *testing.T) {
	d := &daemon{}
	command, env := []string{"read", "data"}, []string{"MODE=fast"}
	description, out, errOut, err := docker.DiagnosticRun(context.Background(), d, "source", "batch", command, env)
	require.NoError(t, err)
	d.requireRun(t, "inspect source", "create")
	require.Equal(t, "batch", d.name)
	require.Equal(t, "source", d.config.Image)
	require.Equal(t, command, []string(d.config.Cmd))
	require.Equal(t, env, d.config.Env)
	require.True(t, d.host.AutoRemove)
	require.True(t, d.attached.Stdout && d.attached.Stderr)
	for _, part := range []string{"source", "batch", "read", "data", "MODE=fast"} {
		require.Contains(t, description, part)
	}
	got, err := io.ReadAll(out)
	require.NoError(t, err)
	require.Equal(t, "row-1 row-2", string(got))
	got, err = io.ReadAll(errOut)
	require.NoError(t, err)
	require.Equal(t, "warning", string(got))
}

func TestContractDockerMissingImage(t *testing.T) {
	d := &daemon{inspectErr: errdefs.NotFound(errors.New("image absent"))}
	_, _, _, err := docker.DiagnosticRun(context.Background(), d, "source", "batch", nil, nil)
	require.NoError(t, err)
	d.requireRun(t, "inspect source", "pull source", "create")
}

func TestContractDockerFailures(t *testing.T) {
	d := &daemon{inspectErr: errors.New("inspect failed")}
	_, _, _, err := docker.DiagnosticRun(context.Background(), d, "source", "batch", nil, nil)
	require.Error(t, err)
	require.Equal(t, []string{"inspect source"}, d.calls)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	d = &daemon{cancel: cancel}
	_, _, _, err = docker.DiagnosticRun(ctx, d, "source", "batch", nil, nil)
	require.Error(t, err)
	require.Contains(t, d.calls, "start id")
	require.Contains(t, d.calls, "stop id")
}
"""
    return interface, adapter, tests
