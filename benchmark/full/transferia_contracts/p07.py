"""Public behavior checks for Transferia P07. """


def contract(number):
    return (
        r"""Expose func DiagnosticDecodeFrame(registryURL, naming, override string, frame []byte) []abstract.ChangeItem
using github.com/transferia/transferia/pkg/abstract. Configure the production registry parser
against the supplied registry, with naming "default" for Debezium, "plain" for the schema title
or message name and a nonempty override taking precedence. Decode a complete Confluent wire frame.
""",
        r"""package engine

import (
    "time"

    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/pkg/abstract"
    policy "github.com/transferia/transferia/pkg/parsers/registry/confluentschemaregistry/table_name_policy"
)

func DiagnosticDecodeFrame(registryURL, naming, override string, frame []byte) []abstract.ChangeItem {
    options := policy.DefaultDerivedTableNamePolicy()
    if naming == "plain" {
        options.Derived.ProtobufTableNamePolicy = policy.ProtobufTableNamePolicyMessageName
        options.Derived.JSONTableNamePolicy = policy.JSONTableNamePolicyTitle
    }
    options.Manual.TableName = override
    parser := NewConfluentSchemaRegistryImpl(registryURL, "", "uname", "pass", false, options, false, logger.Log)
    _, rows := parser.DoOne(abstract.Partition{}, frame, 0, time.Time{})
    return rows
}
""",
        r"""package engine_test

import (
    "encoding/json"
    "testing"

    "github.com/stretchr/testify/require"
    subject "$MODULE"
    registry "github.com/transferia/transferia/tests/helpers/confluent_schema_registry_mock"
)

func registerSchema(t *testing.T, schema, kind string) string {
    t.Helper()
    server := registry.NewConfluentSRMock(nil, nil)
    t.Cleanup(server.Close)
    data, err := json.Marshal(map[string]any{"version": 1, "id": 1, "schema": schema, "schemaType": kind})
    require.NoError(t, err)
    server.AddSchema(t, "sample", 1, 1, string(data))
    return server.URL()
}

func protobufRegistry(t *testing.T) string {
    t.Helper()
    return registerSchema(t, `syntax = "proto3";
        package server.sales.orders;
        message Envelope {
            string source = 2;
            message Audit { int32 number = 1; }
            message Receipt { string code = 3; }
        }
        message Value { string label = 1; }`, "PROTOBUF")
}

func TestContractProtobufIndex(t *testing.T) {
    endpoint := protobufRegistry(t)
    // Schema 1, one message index (1), followed by field 1 containing "ok".
    frame := []byte{0, 0, 0, 0, 1, 2, 2, 10, 2, 'o', 'k'}
    for _, scenario := range []struct{ mode, override, schema, table string }{
        {"default", "", "sales", "orders"},
        {"plain", "", "", "Value"},
        {"default", "custom", "", "custom"},
    } {
        rows := subject.DiagnosticDecodeFrame(endpoint, scenario.mode, scenario.override, frame)
        require.Len(t, rows, 1)
        require.Equal(t, scenario.schema, rows[0].Schema)
        require.Equal(t, scenario.table, rows[0].Table)
        require.Contains(t, rows[0].ColumnValues, "ok")
    }
}

func TestContractProtobufPaths(t *testing.T) {
    endpoint := protobufRegistry(t)
    for _, scenario := range []struct {
        frame []byte
        table, column, value string
    }{
        // The single zero encodes [0]. Field 2 belongs to Envelope.
        {[]byte{0, 0, 0, 0, 1, 0, 18, 3, 'w', 'e', 'b'}, "Envelope", "source", "web"},
        // Zigzag-encoded length 2 and path [0, 1]. Field 3 belongs to Envelope.Receipt.
        {[]byte{0, 0, 0, 0, 1, 4, 0, 2, 26, 4, 'p', 'a', 'i', 'd'}, "Receipt", "code", "paid"},
    } {
        rows := subject.DiagnosticDecodeFrame(endpoint, "plain", "", scenario.frame)
        require.Len(t, rows, 1)
        require.Empty(t, rows[0].Schema)
        require.Equal(t, scenario.table, rows[0].Table)
        require.Equal(t, []string{scenario.column}, rows[0].ColumnNames)
        require.Equal(t, []any{scenario.value}, rows[0].ColumnValues)
    }
}

func TestContractJSONNaming(t *testing.T) {
    endpoint := registerSchema(t, `{"title":"sales.orders","type":"object","properties":{
        "label":{"type":"string"}},"required":["label"]}`, "JSON")
    frame := append([]byte{0, 0, 0, 0, 1}, []byte(`{"label":"ok"}`)...)
    for _, scenario := range []struct{ mode, override, schema, table string }{
        {"default", "", "sales", "orders"},
        {"plain", "", "", "sales.orders"},
        {"default", "custom", "", "custom"},
    } {
        rows := subject.DiagnosticDecodeFrame(endpoint, scenario.mode, scenario.override, frame)
        require.Len(t, rows, 1)
        require.Equal(t, scenario.schema, rows[0].Schema)
        require.Equal(t, scenario.table, rows[0].Table)
        require.Contains(t, rows[0].ColumnValues, "ok")
    }
}
""",
    )
