"""Check the structured logger's opt-in fields at the encoder boundary."""


def contract(number):
    interface = """Provide func DiagnosticSanitize(value any, enc zapcore.ObjectEncoder) error in logger.
Use the same sanitizer as startup, with go.uber.org/zap/zapcore. Exported fields tagged log:"true"
are visible, nested structs and pointers are checked recursively, unapproved fields are masked and
private fields are omitted. Handle nil pointers, collections and unsupported values without exposing
unapproved data. Reject a non-struct root."""
    adapter = r"""package logger

import "go.uber.org/zap/zapcore"

func DiagnosticSanitize(value any, enc zapcore.ObjectEncoder) error {
	return MarshalSanitizedObject(value, enc)
}
"""
    tests = r"""package logger_test

import (
	"encoding/json"
	"testing"

	logger "$MODULE"
	"github.com/stretchr/testify/require"
	"go.uber.org/zap/zapcore"
)

type endpoint struct {
	Host    string `log:"true"`
	Token   string
	private string
}

type settings struct {
	Source      *endpoint         `log:"true"`
	Tags        map[string]string `log:"true"`
	Ports       []int             `log:"true"`
	Missing     *endpoint         `log:"true"`
	Unsupported chan int          `log:"true"`
	Hidden      string
}

func TestContractSanitize(t *testing.T) {
	value := &settings{
		Source: &endpoint{Host: "source", Token: "hide-a", private: "hide-b"},
		Tags:   map[string]string{"region": "west"},
		Ports:  []int{80, 443}, Unsupported: make(chan int), Hidden: "hide-c",
	}
	enc := zapcore.NewMapObjectEncoder()
	require.NoError(t, logger.DiagnosticSanitize(value, enc))
	raw, err := json.Marshal(enc.Fields)
	require.NoError(t, err)
	require.NotContains(t, string(raw), "hide-")
	var fields map[string]any
	require.NoError(t, json.Unmarshal(raw, &fields))
	require.Contains(t, fields, "Hidden")
	source, ok := fields["Source"].(map[string]any)
	require.True(t, ok)
	require.Equal(t, "source", source["Host"])
	require.Contains(t, source, "Token")
	require.NotContains(t, source, "private")
	require.Equal(t, map[string]any{"region": "west"}, fields["Tags"])
	require.Equal(t, []any{float64(80), float64(443)}, fields["Ports"])
	require.Error(t, logger.DiagnosticSanitize(3, zapcore.NewMapObjectEncoder()))
}
"""
    return interface, adapter, tests
