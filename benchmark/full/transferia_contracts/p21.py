"""The expiry decision comes from the credential source, not a wall-clock delay."""


def contract(number):
    interface = """In packer provide func DiagnosticRenew(factory func() (func() ([]byte,error),
func() time.Time,error)) (func() ([]byte,error),error). Use the usual renewable packer. The factory
supplies a packing callback and a callback returning the credential expiry time. Build once on creation,
reuse while valid and renew before the next pack after expiry. Return construction and renewal errors.
Also expose func WithYSRNamespaceIDs(factory ExpirableParserFactory, namespace string, logger log.Logger)
(Parser,error) in github.com/transferia/transferia/pkg/parsers. ExpirableParserFactory is a named
func() (Parser, abstract.Expirer,error) type. Expirer has ExpiresAt() time.Time. The parser must refresh
on Do and DoBatch. Use existing Parser, abstract.Partition and abstract.ChangeItem types."""
    adapter = r"""package packer

import (
	"time"

	"github.com/transferia/transferia/internal/logger"
	"github.com/transferia/transferia/pkg/abstract"
)

type expiry func() time.Time

func (e expiry) ExpiresAt() time.Time {
	return e()
}

type payload struct {
	Packer
	call func() ([]byte, error)
}

func (p payload) Pack(*abstract.ChangeItem, BuilderFunc, BuilderFunc, []byte) ([]byte, error) {
	return p.call()
}

func DiagnosticRenew(factory func() (func() ([]byte, error), func() time.Time, error)) (func() ([]byte, error), error) {
	renew, err := NewPackerRenewableOnExpiration(func() (Packer, abstract.Expirer, error) {
		call, expires, err := factory()
		if err != nil {
			return nil, nil, err
		}
		return payload{call: call}, expiry(expires), nil
	}, logger.Log)
	if err != nil {
		return nil, err
	}
	return func() ([]byte, error) { return renew.Pack(nil, nil, nil, nil) }, nil
}
"""
    tests = r"""package packer_test

import (
	"errors"
	"testing"
	"time"

	packer "$MODULE"
	"github.com/stretchr/testify/require"
	"github.com/transferia/transferia/internal/logger"
	"github.com/transferia/transferia/pkg/abstract"
	"github.com/transferia/transferia/pkg/parsers"
)

type expiry func() time.Time

func (e expiry) ExpiresAt() time.Time {
	return e()
}

func TestContractPackerRenewal(t *testing.T) {
	expires := [2]time.Time{time.Now().Add(time.Hour), time.Now().Add(time.Hour)}
	calls := 0
	failed := errors.New("registry unavailable")
	factory := func() (func() ([]byte, error), func() time.Time, error) {
		calls++
		if calls > 2 {
			return nil, nil, failed
		}
		generation := calls
		value := []byte{byte(generation)}
		return func() ([]byte, error) { return value, nil }, func() time.Time { return expires[generation-1] }, nil
	}
	pack, err := packer.DiagnosticRenew(factory)
	require.NoError(t, err)
	require.Equal(t, 1, calls)
	for _, want := range []byte{1, 1, 2} {
		if want == 2 {
			expires[0] = time.Now().Add(-time.Hour)
		}
		got, err := pack()
		require.NoError(t, err)
		require.Equal(t, []byte{want}, got)
	}
	require.Equal(t, 2, calls)
	expires[1] = time.Now().Add(-time.Hour)
	_, err = pack()
	require.Error(t, err)
	require.Equal(t, 3, calls)
	_, err = packer.DiagnosticRenew(factory)
	require.Error(t, err)
}

type parser struct {
	parsers.Parser
	id string
}

func (p parser) Do(parsers.Message, abstract.Partition) []abstract.ChangeItem {
	return []abstract.ChangeItem{{Table: p.id}}
}

func (p parser) DoBatch(parsers.MessageBatch) []abstract.ChangeItem {
	return []abstract.ChangeItem{{Table: p.id}}
}

func TestContractParserRenewal(t *testing.T) {
	first := time.Now().Add(time.Hour)
	calls := 0
	factory := func() (parsers.Parser, abstract.Expirer, error) {
		calls++
		if calls == 1 {
			return parser{id: "original"}, expiry(func() time.Time { return first }), nil
		}
		return parser{id: "refreshed"}, expiry(func() time.Time { return time.Now().Add(time.Hour) }), nil
	}
	wrapped, err := parsers.WithYSRNamespaceIDs(factory, "ns", logger.Log)
	require.NoError(t, err)
	for i := 0; i < 2; i++ {
		items := wrapped.Do(parsers.Message{}, abstract.Partition{})
		require.Len(t, items, 1)
		require.Equal(t, "original", items[0].Table)
	}
	require.Equal(t, 1, calls)
	first = time.Now().Add(-time.Hour)
	items := wrapped.DoBatch(parsers.MessageBatch{})
	require.Len(t, items, 1)
	require.Equal(t, "refreshed", items[0].Table)
	require.Equal(t, 2, calls)
}
"""
    return interface, adapter, tests
