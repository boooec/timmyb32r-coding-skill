"""Public behavior checks for Transferia P02. """


def contract(number):
    return (
        r"""Expose func DiagnosticDedup(sink abstract.QueueToS3Sink, partition abstract.Partition,
load func(context.Context, abstract.Partition, abstract.TableID) (uint64, int, error)) abstract.QueueToS3Sink.
Use github.com/transferia/transferia/pkg/abstract. The load callback returns a saved
offset and index, or an error. Connect it to the real deduplication middleware. One stream
uses one context and acknowledgement channel. Preserve the existing queue sink API.
When a successful sink result completes any offsets, return them together in one
QueueResult.Offsets slice. Keep one entry per input item in order, including skipped items.
For example, after a restart at (42,1), replay (42,0), (42,1), (42,2), (42,3), (43,0)
in one push or split after (42,1). In both cases the first successful result acknowledges
[42, 42, 42, 42] and keeps 43 pending.
""",
        r"""package offsetdedup

import (
    "context"

    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/pkg/abstract"
)

type diagnosticLoader func(context.Context, abstract.Partition, abstract.TableID) (uint64, int, error)

func (f diagnosticLoader) LoadLastPosition(ctx context.Context, partition abstract.Partition, table abstract.TableID) (*Position, error) {
    offset, index, err := f(ctx, partition, table)
    if err != nil {
        return nil, err
    }
    return &Position{Offset: offset, Index: index}, nil
}

func DiagnosticDedup(sink abstract.QueueToS3Sink, partition abstract.Partition,
    load func(context.Context, abstract.Partition, abstract.TableID) (uint64, int, error)) abstract.QueueToS3Sink {
    return NewOffsetDedup(sink, diagnosticLoader(load), partition, logger.Log)
}
""",
        r"""package offsetdedup_test

import (
    "context"
    "errors"
    "testing"
    "time"

    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/abstract/changeitem"
    subject "$MODULE"
)

type recorder struct {
    batches chan []abstract.ChangeItem
    failure error
}

func (s *recorder) Close() error { return nil }

func (s *recorder) AsyncV2Push(ctx context.Context, results chan<- abstract.AsyncPushResult, rows []abstract.ChangeItem) {
    s.batches <- append([]abstract.ChangeItem(nil), rows...)
    offsets := make([]uint64, len(rows))
    for i, row := range rows {
        offsets[i] = row.QueueMessageMeta.Offset
    }
    select {
    case results <- &abstract.QueueSourceAsyncPushResult{Result: abstract.QueueResult{Offsets: offsets}, Err: s.failure}:
    case <-ctx.Done():
    }
}

func item(offset uint64, index int) abstract.ChangeItem {
    return abstract.ChangeItem{
        Schema: "public", Table: "events",
        QueueMessageMeta: changeitem.QueueMessageMeta{Offset: offset, Index: index},
    }
}

func receive(t *testing.T, results <-chan abstract.AsyncPushResult) abstract.AsyncPushResult {
    t.Helper()
    select {
    case result := <-results:
        return result
    case <-time.After(3*time.Second):
        t.Fatal("no acknowledgment")
        return nil
    }
}

func TestContractSavedIndexZero(t *testing.T) {
    sink := &recorder{batches: make(chan []abstract.ChangeItem, 4)}
    stream := subject.DiagnosticDedup(sink, abstract.NewPartition("orders", 2),
        func(context.Context, abstract.Partition, abstract.TableID) (uint64, int, error) {
            return 10, 0, nil
        })
    defer stream.Close()
    results := make(chan abstract.AsyncPushResult, 8)
    stream.AsyncV2Push(t.Context(), results, []abstract.ChangeItem{item(10, 0)})
    result := receive(t, results)
    require.NoError(t, result.GetError())
    require.Equal(t, []uint64{10}, result.GetResult().(abstract.QueueResult).Offsets)
    require.Empty(t, sink.batches)
}

func TestContractIndexedRecovery(t *testing.T) {
    t.Run("mixed", func(t *testing.T) { checkIndexedRecovery(t, false, nil) })
    t.Run("split", func(t *testing.T) { checkIndexedRecovery(t, true, nil) })
}

func TestContractSinkFailure(t *testing.T) {
    failure := errors.New("write failed")
    t.Run("mixed", func(t *testing.T) { checkIndexedRecovery(t, false, failure) })
    t.Run("split", func(t *testing.T) { checkIndexedRecovery(t, true, failure) })
}

func checkIndexedRecovery(t *testing.T, split bool, failure error) {
    ctx, cancel := context.WithCancel(t.Context())
    defer cancel()
    sink := &recorder{batches: make(chan []abstract.ChangeItem, 4), failure: failure}
    partition := abstract.NewPartition("orders", 2)
    loads := make(chan abstract.TableID, 4)
    stream := subject.DiagnosticDedup(sink, partition, func(_ context.Context, p abstract.Partition, table abstract.TableID) (uint64, int, error) {
        if p != partition {
            return 0, 0, errors.New("wrong partition")
        }
        loads <- table
        return 10, 1, nil
    })
    defer stream.Close()
    results := make(chan abstract.AsyncPushResult, 8)
    prefix := []abstract.ChangeItem{item(10, 0), item(10, 1)}
    suffix := []abstract.ChangeItem{item(10, 2), item(11, 0)}
    if split {
        stream.AsyncV2Push(ctx, results, prefix)
        require.Empty(t, results, "offset 10 may still have more items")
        require.Empty(t, sink.batches)
        stream.AsyncV2Push(ctx, results, suffix)
    } else {
        stream.AsyncV2Push(ctx, results, append(prefix, suffix...))
    }
    first := receive(t, results)
    require.Len(t, sink.batches, 1)
    require.Equal(t, []abstract.ChangeItem{item(10, 2), item(11, 0)}, <-sink.batches)
    if failure != nil {
        require.ErrorIs(t, first.GetError(), failure)
        return
    }
    require.NoError(t, first.GetError())
    require.Equal(t, []uint64{10, 10, 10}, first.GetResult().(abstract.QueueResult).Offsets)
    stream.AsyncV2Push(ctx, results, []abstract.ChangeItem{item(11, 1), item(12, 0)})
    second := receive(t, results)
    require.NoError(t, second.GetError())
    require.Equal(t, []uint64{11, 11}, second.GetResult().(abstract.QueueResult).Offsets)
    require.Len(t, loads, 1)
    require.Equal(t, abstract.TableID{Namespace: "public", Name: "events"}, <-loads)
}
""",
    )
