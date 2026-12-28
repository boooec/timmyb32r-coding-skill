"""Single-worker snapshot scheduling with incremental and complete sources."""


def contract(number):
    interface = """Provide func DiagnosticSchedule(ctx context.Context, storage abstract.Storage,
tables []abstract.TableDescription, operation string, worker int, cp coordinator.Coordinator)
([]*abstract.OperationTablePart, error) in the table_part_provider package. Use the single-worker
scheduler to load and drain parts in order. For an ordinary storage use the complete table list and
assign the worker. For abstract.AsyncOperationPartsStorage consume its provider through completion
and release it. In both paths preserve filters directly or by reference in coordinator state for
transfer "transfer". Register the parts with cp. Propagate source errors and cancellation."""
    adapter = r"""package table_part_provider

import (
	"context"

	"github.com/transferia/transferia/pkg/abstract"
	"github.com/transferia/transferia/pkg/abstract/coordinator"
)

func DiagnosticSchedule(ctx context.Context, storage abstract.Storage, tables []abstract.TableDescription,
	operation string, worker int, cp coordinator.Coordinator) ([]*abstract.OperationTablePart, error) {
	provider, err := NewSingleWorkerTPPFull(ctx, storage, nil, tables, nil, operation, worker, cp)
	if err != nil {
		return nil, err
	}
	err = provider.AsyncLoadPartsIfNeeded(ctx, storage, tables, cp, "transfer", operation, ctx.Err)
	if err != nil {
		return nil, err
	}
	var parts []*abstract.OperationTablePart
	for {
		part, err := provider.NextOperationTablePart(ctx)
		if err != nil || part == nil {
			return parts, err
		}
		parts = append(parts, part)
	}
}
"""
    tests = r"""package table_part_provider_test

import (
	"context"
	"errors"
	"testing"
	"time"

	schedule "$MODULE"
	"github.com/stretchr/testify/require"
	"github.com/transferia/transferia/pkg/abstract"
	"github.com/transferia/transferia/pkg/abstract/coordinator"
)

type storage struct {
	abstract.Storage
}

type incremental struct {
	storage
	abstract.ShardingContextStorage
	released bool
	fail     error
}

func (s *incremental) TotalPartsCount(context.Context, []abstract.TableDescription) (uint64, error) {
	return 2, nil
}

func (s *incremental) AsyncPartsProvider([]abstract.TableDescription) (abstract.TableDescProvider, context.CancelFunc, error) {
	queue := []abstract.TableDescription{{Schema: "sales", Name: "first", Filter: "id < 7"}, {Schema: "sales", Name: "next", Filter: "id >= 7"}}
	return func(ctx context.Context, limit uint64) ([]abstract.TableDescription, error) {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		if s.fail != nil || len(queue) == 0 {
			return nil, s.fail
		}
		first := queue[:1]
		queue = queue[1:]
		return first, nil
	}, func() { s.released = true }, nil
}

type registry struct {
	coordinator.Coordinator
	parts   []*abstract.OperationTablePart
	filters map[string]*coordinator.TransferStateData
}

func (r *registry) CreateOperationTablesParts(operation string, parts []*abstract.OperationTablePart) error {
	if operation != "op" {
		return errors.New("wrong operation")
	}
	r.parts = append(r.parts, parts...)
	return nil
}

func (r *registry) SetTransferState(transfer string, data map[string]*coordinator.TransferStateData) error {
	if transfer != "transfer" {
		return errors.New("wrong transfer")
	}
	for id, item := range data {
		r.filters[id] = item
	}
	return nil
}

func (r *registry) GetTransferState(string) (map[string]*coordinator.TransferStateData, error) {
	return r.filters, nil
}

func (r *registry) filter(t *testing.T, part *abstract.OperationTablePart) string {
	t.Helper()
	data := r.filters[part.Filter]
	if data == nil {
		return part.Filter
	}
	value, ok := data.Generic.(string)
	require.True(t, ok)
	return value
}

func TestContractSchedules(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	r := &registry{filters: make(map[string]*coordinator.TransferStateData)}
	tables := []abstract.TableDescription{{Name: "all", Filter: "id > 3"}}
	parts, err := schedule.DiagnosticSchedule(ctx, storage{}, tables, "op", 2, r)
	require.NoError(t, err)
	require.Len(t, parts, 1)
	require.Equal(t, "all", parts[0].Name)
	require.Equal(t, string(tables[0].Filter), r.filter(t, parts[0]))
	require.NotNil(t, parts[0].WorkerIndex)
	require.Equal(t, 2, *parts[0].WorkerIndex)
	require.Equal(t, parts, r.parts)

	r.parts = nil
	source := &incremental{}
	parts, err = schedule.DiagnosticSchedule(ctx, source, tables, "op", 2, r)
	require.NoError(t, err)
	require.True(t, source.released)
	require.Len(t, parts, 2)
	require.Equal(t, parts, r.parts)
	for i, name := range []string{"first", "next"} {
		require.Equal(t, name, parts[i].Name)
		require.Equal(t, "sales", parts[i].Schema)
		require.Equal(t, []string{"id < 7", "id >= 7"}[i], r.filter(t, parts[i]))
	}
}

func TestContractCancellation(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	source := &incremental{}
	_, err := schedule.DiagnosticSchedule(ctx, source, nil, "op", 1, &registry{})
	require.Error(t, err)
	source.fail = errors.New("source failed")
	_, err = schedule.DiagnosticSchedule(t.Context(), source, nil, "op", 1, &registry{})
	require.Error(t, err)
	require.True(t, source.released)
}
"""
    return interface, adapter, tests
