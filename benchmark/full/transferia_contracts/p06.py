"""Public behavior checks for Transferia P06. """


def contract(number):
    return (
        r"""Expose func DiagnosticRawParser(table, keyType, valueType string, timestamp, headers bool, failureSuffix string)
(interface {
    Do(parsers.Message, abstract.Partition) []abstract.ChangeItem
    DoBatch(parsers.MessageBatch) []abstract.ChangeItem
}, error).
Use github.com/transferia/transferia/pkg/parsers and pkg/abstract. The types are "bytes",
"string" and "json". An empty key type disables the key column. Configure the production
parser with these options. Preserve topic, partition, offset, and the selected columns.
Columns topic, partition, offset use the message coordinates. Accept uint32 or uint64 offsets.
Use timestamp (time.Time), headers (map[string]string), key and value as configured, in schema order.
Route invalid data to table + failureSuffix with the source bytes in value and a failure_reason.
""",
        r"""package engine

import (
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/parsers"
    model "github.com/transferia/transferia/pkg/parsers/registry/raw_to_table/raw_to_table_model"
)

func DiagnosticRawParser(table, keyType, valueType string, timestamp, headers bool, failureSuffix string) (interface {
    Do(parsers.Message, abstract.Partition) []abstract.ChangeItem
    DoBatch(parsers.MessageBatch) []abstract.ChangeItem
}, error) {
    types := map[string]model.DataType{"bytes": model.Bytes, "string": model.String, "json": model.JSON}
    return NewRawToTable(&CommonConfig{
        TableName: table, ValueType: types[valueType], IsKeyEnabled: keyType != "",
        KeyType: types[keyType], IsTimestampEnabled: timestamp, IsHeadersEnabled: headers,
        DLQSuffix: failureSuffix,
    })
}
""",
        r"""package engine_test

import (
    "testing"
    "time"

    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/parsers"
    subject "$MODULE"
)

func rowValues(t *testing.T, row abstract.ChangeItem) map[string]any {
    t.Helper()
    require.NotNil(t, row.TableSchema)
    require.Equal(t, row.TableSchema.ColumnNames(), row.ColumnNames)
    require.Len(t, row.ColumnValues, len(row.ColumnNames))
    values := row.AsMap()
    require.Len(t, values, len(row.ColumnNames), "duplicate column name")
    if offset, ok := values["offset"].(uint32); ok { values["offset"] = uint64(offset) }
    return values
}

func TestContractRawRows(t *testing.T) {
    parser, err := subject.DiagnosticRawParser("events", "string", "bytes", true, true, "_fail")
    require.NoError(t, err)
    partition := abstract.Partition{Topic: "logs", Partition: 2}
    first := parsers.Message{
        Offset: 9, WriteTime: time.Unix(42, 0), Headers: map[string]string{"version": "2"},
        Key: []byte("row-1"), Value: []byte{0, 255},
    }
    second := parsers.Message{Offset: 10, Key: []byte("row-2"), Value: []byte("next")}
    one := parser.Do(first, partition)
    require.Len(t, one, 1)
    require.Equal(t, "events", one[0].Table)
    expected := map[string]any{
        "topic": "logs", "partition": partition.Partition, "offset": first.Offset,
        "timestamp": first.WriteTime, "headers": first.Headers, "key": "row-1", "value": first.Value,
    }
    require.Equal(t, expected, rowValues(t, one[0]))
    batch := parser.DoBatch(parsers.MessageBatch{Topic: partition.Topic, Partition: partition.Partition,
        Messages: []parsers.Message{first, second}})
    require.Len(t, batch, 2)
    require.Equal(t, expected, rowValues(t, batch[0]))
    next := rowValues(t, batch[1])
    require.Equal(t, second.Offset, next["offset"])
    require.Equal(t, second.Value, next["value"])
}

func TestContractInvalidJSON(t *testing.T) {
    parser, err := subject.DiagnosticRawParser("logs", "", "json", false, false, "_rejected")
    require.NoError(t, err)
    partition := abstract.Partition{Topic: "events", Partition: 1}
    valid := parser.Do(parsers.Message{Offset: 1, Value: []byte("{}")}, partition)
    require.Len(t, valid, 1)
    require.Equal(t, "logs", valid[0].Table)
    require.ElementsMatch(t, []string{"topic", "partition", "offset", "value"}, valid[0].ColumnNames)
    require.Equal(t, uint64(1), rowValues(t, valid[0])["offset"])
    broken := parser.Do(parsers.Message{Offset: 2, Value: []byte("{")}, partition)
    require.Len(t, broken, 1)
    require.Equal(t, "logs_rejected", broken[0].Table)
    rejected := rowValues(t, broken[0])
    require.Equal(t, []byte("{"), rejected["value"])
    require.NotEmpty(t, rejected["failure_reason"])
}
""",
    )
