"""Reference corrections for requests whose historical revisions lost required behavior."""

from benchmark.full.catalog_checks import Blocked


def original_imports(data):
    """Keep the original E02 module path when upstream later renamed its repository."""
    return data.replace(b"github.com/transferia/transferia/", b"github.com/doublecloud/transfer/")


def kafka_reference(source):
    """Keep the original terminal cause visible even on a later rejected submission."""
    stopped = b'return xerrors.New("parse queue is already closed")'
    if source.count(stopped) != 1:
        raise Blocked("The historical queue stop condition has changed")
    return source.replace(stopped, b"if err := p.Error(); err != nil {\n\t\t\treturn err\n\t\t}\n\t\t" + stopped)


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


def ddl_reference(source):
    """Keep the original ApplyCommands entry point for the public DDL client."""
    if source.count(b"ApplyCommands(") != 3:
        raise Blocked("Unexpected PostgreSQL DDL entry points")
    return source.replace(b"ApplyCommands(", b"applyCommandsWithTask(") + b"""
func ApplyCommands(commands []*pgDumpItem, transfer model.Transfer, registry core_metrics.Registry, types ...string) error {
    return applyCommandsWithTask(commands, transfer, &model.TransferOperation{}, registry, types...)
}
"""


def trace_reference(source):
    """The depth limit bounds cycles. Equal messages can come from different frames."""
    start = source.index(b'\t\tkey := fmt.Sprintf("%T:%s", err, err.Error())')
    end = source.index(b"\t\tif errStack", start)
    return (source[:start] + source[end:]).replace(b'\t"fmt"\n', b"").replace(
        b"\tseen := make(map[string]bool)\n", b"")
