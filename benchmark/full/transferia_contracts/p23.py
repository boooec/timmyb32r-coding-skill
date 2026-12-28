"""Observe the polling window through file discovery, commits and restart."""


def contract(number):
    return (
        """Expose NewLWindow(overlap time.Duration, minimum int) *LWindow, with IsNewFile(timestampNS int64,
name string) (bool, error), Commit(timestampNS int64, name string, listing time.Duration) error,
Serialize() []byte and Deserialize([]byte) error. Keep pending files eligible; a committed name must
not reappear within the retained window. The lower boundary is inclusive.""",
        "",
        r"""package l_window_test

import (
    "testing"
    "time"

    "github.com/stretchr/testify/require"
    window "$MODULE"
)

func TestContractRestart(t *testing.T) {
    w := window.NewLWindow(time.Nanosecond, 1)
    next, err := w.IsNewFile(10, "committed")
    require.NoError(t, err)
    require.True(t, next)
    require.NoError(t, w.Commit(10, "committed", time.Nanosecond))
    next, err = w.IsNewFile(11, "pending")
    require.NoError(t, err)
    require.True(t, next)
    restored := window.NewLWindow(time.Nanosecond, 1)
    require.NoError(t, restored.Deserialize(w.Serialize()))
    next, err = restored.IsNewFile(10, "committed")
    require.NoError(t, err)
    require.False(t, next)
    next, err = restored.IsNewFile(11, "pending")
    require.NoError(t, err)
    require.True(t, next)
    require.NoError(t, restored.Commit(11, "pending", time.Nanosecond))
    next, err = restored.IsNewFile(10, "late")
    require.NoError(t, err)
    require.True(t, next)
}

func TestContractBoundaries(t *testing.T) {
    w := window.NewLWindow(2*time.Nanosecond, 1)
    for _, ts := range []int64{10, 20, 23, 25} {
        name := time.Unix(0, ts).String()
        next, err := w.IsNewFile(ts, name)
        require.NoError(t, err)
        require.True(t, next)
        require.NoError(t, w.Commit(ts, name, 3*time.Nanosecond))
    }
    next, err := w.IsNewFile(19, "too old")
    require.NoError(t, err)
    require.False(t, next)
    next, err = w.IsNewFile(20, "boundary")
    require.NoError(t, err)
    require.True(t, next)
}
""",
    )
