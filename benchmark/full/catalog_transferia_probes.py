"""Transferia checks whose public interfaces changed between historical revisions."""

from pathlib import Path
import tempfile

from benchmark.full.catalog_checks import Blocked


SNAPSHOT_CHECKS = br"""package sink

import (
    "bytes"
    "compress/gzip"
    "io"
    "strings"
    "testing"

    "github.com/stretchr/testify/require"
    s3 "github.com/transferia/transferia/pkg/providers/s3"
    "github.com/transferia/transferia/pkg/providers/s3/sink/writer"
)

func TestLocalSnapshotRotation(t *testing.T) {
    testRotationParquet(t)
}

func TestSnapshotGzipStream(t *testing.T) {
    output := newMockWriteCloser()
    stream := writer.NewWriter(s3.GzipEncoding, output)
    block := strings.Repeat("line of data\n", 1000)
    for range 100 {
        written, err := stream.Write([]byte(block))
        require.NoError(t, err)
        require.Equal(t, len(block), written)
    }
    require.NoError(t, stream.Close())
    require.True(t, output.IsClosed())
    decoded, err := gzip.NewReader(bytes.NewBufferString(output.String()))
    require.NoError(t, err)
    data, err := io.ReadAll(decoded)
    require.NoError(t, err)
    require.NoError(t, decoded.Close())
    require.Equal(t, strings.Repeat(block, 100), string(data))
}
"""


def original_imports(data):
    """Keep the original E02 module path when upstream later renamed its repository."""
    return data.replace(b"github.com/transferia/transferia/", b"github.com/doublecloud/transfer/")


def retained(probe, task, number):
    """Keep the original assertion as the public capture and parser APIs evolve."""
    if task == "E02" and number >= 3:
        probe = probe.replace(".CapturingGroupArr()", ".CapturingGroups()")
        probe = probe.replace("require.Len(t, groups, 1)", "require.Equal(t, 1, groups.GroupsNum())")
        probe = probe.replace("abstract.ResolveMatchedOps(sql, groups[0])", "groups.GroupToText(sql, 0)")
    if task == "E03":
        probe = probe.replace("func(data int) []abstract.ChangeItem {", "func(data int) ([]abstract.ChangeItem, error) {")
        probe = probe.replace("return []abstract.ChangeItem{{ColumnValues: []any{data}}}",
                              "return []abstract.ChangeItem{{ColumnValues: []any{data}}}, nil")
    return probe


def kafka_reference(source):
    """Keep the original terminal cause visible even on a later rejected submission."""
    stopped = b'return xerrors.New("parse queue is already closed")'
    if source.count(stopped) != 1:
        raise Blocked("The historical queue stop condition has changed")
    return source.replace(stopped, b"if err := p.Error(); err != nil {\n\t\t\treturn err\n\t\t}\n\t\t" + stopped)


def kafka_source_only(kafka, files):
    """Reuse the original offline provider probe's source and registration scope."""
    folder = kafka.PACKAGE
    result = dict(files)
    for name in ("recipe.go", "sink.go"):
        result.pop(f"{folder}/{name}", None)
    methods = {
        "provider.go": ("func (p *Provider) Sink(", "func (p *Provider) SnapshotSink("),
        "model_destination.go": ("func (d *KafkaDestination) Compatible(",),
    }
    with tempfile.TemporaryDirectory() as work:
        for name, functions in methods.items():
            path = f"{folder}/{name}"
            data = result.get(path, b"")
            if not all(method.encode() in data for method in functions):
                continue
            staged = Path(work) / name
            staged.write_bytes(data)
            result[path] = kafka._source_only(staged, functions).encode()
    return result


def kafka(source, name, files):
    """Run the registration and commit-failure probes on the partitioned source API."""
    route = source.ROUTE.replace("providers.AsyncReplication", "providers.PartitionableSource")
    if name == "P05":
        return source.ROUTE_IMPORTS + route
    imports = source.COMMIT_IMPORTS.replace("pkg/parsequeue\"", "pkg/parsequeue/queue_to_s3\"")
    if "pkg/providers/s3/model/model_destination.go" in files:
        imports = imports.replace('"github.com/transferia/transferia/pkg/providers/s3"',
                                  's3 "github.com/transferia/transferia/pkg/providers/s3/model"')
    imports = imports.replace('mocksink "github.com/transferia/transferia/tests/helpers/mock_sink"',
                              '"github.com/transferia/transferia/pkg/util/throttler"')
    constructor = "NewWaitable" if name == "E03-3" else "New"
    commit = source.COMMIT.replace("newSource(&KafkaSource{Topic: \"events\"}, logger.Log,",
                                   "newBaseSource(&KafkaSource{Topic: \"events\"}, throttler.NewStubThrottler(), logger.Log,")
    commit = commit.replace("src.parseBatch(batch, false)", "src.parseWithSynchronizeEvent(batch)")
    commit = commit.replace("Offset: 7}", 'Offset: 7, Value: []byte("row")}')
    commit = commit.replace("q := parsequeue.NewWaitableWithErrors", "partition := &PartitionSource{Source: src, partition: 3}\n\tq := queue_to_s3_parsequeue." + constructor)
    commit = commit.replace("mocksink.NewMockAsyncSink(nil), parse, src.ack", "probeSink{}, parse, partition.queueToS3Ack")
    return imports + route + commit + _KAFKA_SINK


_KAFKA_SINK = r"""
type probeSink struct{}

func (probeSink) Close() error { return nil }
func (probeSink) AsyncV2Push(ctx context.Context, ack chan<- abstract.AsyncPushResult, items []abstract.ChangeItem) {
    offsets := make([]uint64, len(items))
    for i, item := range items {
        offsets[i] = item.QueueMessageMeta.Offset
    }
    ack <- &abstract.QueueSourceAsyncPushResult{Result: abstract.QueueResult{Offsets: offsets}}
}
"""


POSTGRES_BUDGET = r"""package postgres_test

import (
    "fmt"
    "os"
    "strings"
    "testing"

    "github.com/jackc/pgx/v4/pgxpool"
    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/library/go/core/metrics/solomon"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/providers/postgres"
)

func TestBudgetAcrossBulkFallback(t *testing.T) {
    ctx := t.Context()
    dsn := fmt.Sprintf("host=%s port=%s user=%s password=%s dbname=%s sslmode=disable",
        os.Getenv("PG_LOCAL_HOST"), os.Getenv("PG_LOCAL_PORT"), os.Getenv("PG_LOCAL_USER"),
        os.Getenv("PG_LOCAL_PASSWORD"), os.Getenv("PG_LOCAL_DATABASE"))
    pool, err := pgxpool.Connect(ctx, dsn)
    require.NoError(t, err)
    defer pool.Close()
    _, err = pool.Exec(ctx, "CREATE TABLE public.budget_probe (label text)")
    require.NoError(t, err)
    target := &postgres.PgDestination{MaxPostgresQueryBytes: 80}
    sink, err := postgres.NewSinkWithPool(ctx, logger.Log, "budget", target.ToSinkParams(),
        solomon.NewRegistry(solomon.NewRegistryOpts()), pool)
    require.NoError(t, err)

    schema := abstract.NewTableSchema([]abstract.ColSchema{
        {ColumnName: "label", DataType: "utf8", OriginalType: "pg:text"},
    })
    row := abstract.ChangeItem{
        Kind: abstract.InsertKind, Schema: "public", Table: "budget_probe",
        TableSchema: schema, ColumnNames: []string{"label"}, ColumnValues: []any{"ok"},
    }
    oversized := row
    oversized.ColumnValues = []any{strings.Repeat("x", 100)}
    require.Error(t, sink.Push([]abstract.ChangeItem{oversized, row}))
    var count int
    require.NoError(t, pool.QueryRow(ctx, "SELECT count(*) FROM public.budget_probe").Scan(&count))
    require.Zero(t, count)

    require.NoError(t, sink.Push([]abstract.ChangeItem{row}))
    var label string
    require.NoError(t, pool.QueryRow(ctx, "SELECT label FROM public.budget_probe").Scan(&label))
    require.Equal(t, "ok", label)
}
"""


def postgres_reference(files):
    """Apply the byte budget to every SQL statement, including the fallback path."""
    path = "pkg/providers/postgres/sink.go"
    source = files[path].decode()
    start = source.index("\t\tqueriesBatchSizeInBytes := uint64(0)")
    end = source.index("\n\t\terr := s.executeQueries(", start)
    source = source[:start] + """\t\tcount := queryBatchSize(queries[processedQueries:], maxBytes)
\t\tif count == 0 {
\t\t\treturn xerrors.Errorf("single statement exceeds byte budget for %s", table)
\t\t}
\t\tbatchFinishI := processedQueries + count
""" + source[end:]
    start = source.index("func (s *sink) buildQueries(")
    end = source.index("\treturn result, nil", start)
    source = source[:end] + """\tfor _, query := range result {
\t\tif uint64(len(query)) > s.config.MaxPostgresQueryBytes() {
\t\t\treturn nil, xerrors.Errorf("single statement exceeds byte budget for %s", table)
\t\t}
\t}
""" + source[end:]
    start = source.index("\t\tif estimatedBytes > maxBytes {")
    end = source.index("\n\t\tif currentRows > 0 {", start)
    source = source[:start] + """\t\tif estimatedBytes > maxBytes {
\t\t\tif currentRows > 0 {
\t\t\t\tflush()
\t\t\t\treset()
\t\t\t}
\t\t\tif uint64(sb.Len()) + tupleBytes + trailerBytes > maxBytes {
\t\t\t\treturn nil, xerrors.Errorf("single row tuple too large for multi-row insert into %s", table)
\t\t\t}
\t\t}
""" + source[end:]
    files[path] = (source + """
func queryBatchSize(queries []string, limit uint64) int {
\tvar used uint64
\tfor index, query := range queries {
\t\tif index > 0 {
\t\t\tused++
\t\t}
\t\tused += uint64(len(query))
\t\tif used > limit {
\t\t\treturn index
\t\t}
\t}
\treturn len(queries)
}
""").encode()


def nginx_reference(initial, current):
    """Later revisions dropped the first request's inferred types. Keep that mapping."""
    table = initial.decode().split("// nginxWellKnownTokenTypes", 1)[1].split("type nginxToken", 1)[0]
    source = current.decode()
    types = "ytschema" if 'ytschema "go.ytsaurus.tech/yt/go/schema"' in source else "schema"
    table = ("// nginxWellKnownTokenTypes" + table).replace("schema.", types + ".")
    source = source.replace("type nginxToken struct", table + "type nginxToken struct")
    source = source.replace("var fields []string", f"var fields []string\n\tvar fieldTypes []{types}.Type")
    source = source.replace("fields = append(fields, makeUniqueColumnName(tok.Value, usedNames))",
                            f"""fields = append(fields, makeUniqueColumnName(tok.Value, usedNames))
		fieldType, known := nginxWellKnownTokenTypes[tok.Value]
		if !known {{
			fieldType = {types}.TypeString
		}}
		fieldTypes = append(fieldTypes, fieldType)""")
    source = source.replace(f"name, {types}.TypeString, false", "name, fieldTypes[idx], false")
    return source.replace(f'"nginx:%s", {types}.TypeString', '"nginx:%s", fieldTypes[idx]').encode()


NGINX_TYPES = br"""
func TestCompileFormatSchemaTypes(t *testing.T) {
    format, err := compileFormat(`"$status" "$request_time" "[$time_local]" "$host"`)
    require.NoError(t, err)
    require.Len(t, format.schema, 4)
    for i, datatype := range []schema.Type{schema.TypeInt64, schema.TypeFloat64, schema.TypeDatetime, schema.TypeString} {
        require.Equal(t, datatype.String(), format.schema[i].DataType)
        require.Equal(t, fmt.Sprint(i), format.schema[i].Path)
    }
}

func TestUpstreamVariablesAreString(t *testing.T) {
    format, err := compileFormat("$upstream_status $upstream_response_time $upstream_connect_time $upstream_header_time $upstream_response_length")
    require.NoError(t, err)
    require.Len(t, format.schema, 5)
    for _, col := range format.schema {
        require.Equal(t, schema.TypeString.String(), col.DataType)
    }
}
"""


def nginx(boundary):
    """Supply an in-memory object and pusher to the existing reader probes."""
    probe = boundary.NGINX_TEST.replace('"github.com/transferia/transferia/pkg/providers/s3"',
                                        's3 "github.com/transferia/transferia/pkg/providers/s3/model"')
    probe = probe.replace("s3.Error", "s3.NginxUnexpectedFieldBehaviorError")
    # A final variable consumes the rest of the line unless the template
    # terminates it explicitly. The exported pusher sends only nonempty chunks.
    probe = probe.replace("$remote_addr||$status||$host", "$remote_addr||$status||$host||")
    probe = probe.replace("require.Len(t, dst.chunks, 2)", "require.Len(t, dst.chunks, 1)")
    probe = probe.replace('"unexpected fields"', '"unexpected extra fields"')
    package, _, body = probe.partition("import (")
    return package + "import (" + _NGINX_IMPORTS + body + _NGINX_HELPERS


_NGINX_IMPORTS = r"""
    "context"
    "io"
    "strings"
    "time"

    "github.com/aws/aws-sdk-go/aws"
    "github.com/aws/aws-sdk-go/aws/request"
    "github.com/aws/aws-sdk-go/aws/session"
    aws_s3 "github.com/aws/aws-sdk-go/service/s3"
    "github.com/aws/aws-sdk-go/service/s3/s3iface"
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/library/go/core/metrics/solomon"
    "github.com/transferia/transferia/pkg/providers/s3/pusher"
    "github.com/transferia/transferia/pkg/stats"
"""

_NGINX_HELPERS = r"""
func TestIndependentNginxPhysicalLines(t *testing.T) {
    src := nginxSource(`"$request" "$status"`)
    src.Format.NginxSetting.BlockSize = 12
    src.Format.NginxSetting.UnexpectedFieldBehavior = s3.NginxUnexpectedFieldBehaviorError
    input := "\r\n\"GET /a\" \"200\"  \r\n\"GET /b\" \"201\""
    dst := newRecordingPusher()
    require.NoError(t, memoryReader(t, src, input).Read(t.Context(), "access.log", dst))
    var rows []abstract.ChangeItem
    for _, chunk := range dst.chunks {
        rows = append(rows, chunk.Items...)
    }
    require.Len(t, rows, 2)
    require.Equal(t, []any{"access.log", uint64(1), "GET /a", int64(200)}, rows[0].ColumnValues)
    require.Equal(t, []any{"access.log", uint64(2), "GET /b", int64(201)}, rows[1].ColumnValues)
    broken := "\"unterminated\r\n\"GET /b\" \"201\""
    require.Error(t, memoryReader(t, src, broken).Read(t.Context(), "access.log", newRecordingPusher()))
}

type probeObject struct {
    s3iface.S3API
    data string
}

func (o *probeObject) HeadObjectWithContext(context.Context, *aws_s3.HeadObjectInput, ...request.Option) (*aws_s3.HeadObjectOutput, error) {
    return &aws_s3.HeadObjectOutput{ContentLength: aws.Int64(int64(len(o.data))), LastModified: aws.Time(time.Unix(1, 0))}, nil
}

func (o *probeObject) GetObjectWithContext(context.Context, *aws_s3.GetObjectInput, ...request.Option) (*aws_s3.GetObjectOutput, error) {
    body := io.NopCloser(strings.NewReader(o.data))
    return &aws_s3.GetObjectOutput{Body: body, ContentLength: aws.Int64(int64(len(o.data)))}, nil
}

func nginxSource(format string) *s3.S3Source {
    return &s3.S3Source{
        Bucket: "test", TableName: "events", ReadBatchSize: 10,
        UnparsedPolicy: s3.UnparsedPolicyFail,
        Format: s3.Format{NginxSetting: &s3.NginxSetting{Format: format, BlockSize: 1024}},
    }
}

func memoryReader(t *testing.T, src *s3.S3Source, input string) *NginxReader {
    t.Helper()
    sess, err := session.NewSession(&aws.Config{Region: aws.String("us-east-1")})
    require.NoError(t, err)
    metrics := stats.NewSourceStats(solomon.NewRegistry(solomon.NewRegistryOpts()))
    raw, err := NewNginxReader(src, logger.Log, sess, metrics)
    require.NoError(t, err)
    r := raw.(*NginxReader)
    r.client = &probeObject{data: input}
    return r
}

type recordingPusher struct {
    chunks []pusher.Chunk
}

func newRecordingPusher() *recordingPusher { return &recordingPusher{} }
func (r *recordingPusher) IsEmpty() bool { return len(r.chunks) == 0 }
func (r *recordingPusher) Ack(chunk pusher.Chunk) (bool, error) { return chunk.Completed, nil }
func (r *recordingPusher) Push(_ context.Context, chunk pusher.Chunk) error {
    r.chunks = append(r.chunks, chunk)
    return nil
}
"""
