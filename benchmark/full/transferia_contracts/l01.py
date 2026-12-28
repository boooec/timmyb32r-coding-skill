"""Public observations of error propagation across the successive Transferia changes."""

_TRACE = """Expose ContractTrace(err error) string. The public caller passes xerrors
wrappers, ordinary errors and nil. Return the compact trace inside out."""

_REFERENCE = r"""package errors

func ContractTrace(err error) string { return ExtractShortStackTrace(err) }
"""

_TESTS = r"""package errors_test

import (
    "errors"
    "testing"

    "github.com/stretchr/testify/require"
    subject "$MODULE"
    "github.com/transferia/transferia/library/go/core/xerrors"
    @IMPORTS@
)

func leafFailure() error {
    return xerrors.Errorf("failed: %w", errors.New("bad input"))
}

type traceCaller struct{}

func (traceCaller) load() error {
    return xerrors.Errorf("load: %w", leafFailure())
}

func TestContractTrace(t *testing.T) {
    require.Equal(t, "leafFailure.traceCaller.load", subject.ContractTrace(traceCaller{}.load()))
    require.Empty(t, subject.ContractTrace(nil))
    require.Empty(t, subject.ContractTrace(errors.New("plain")))
}
"""

_CYCLE = r"""
type cycle struct{}

func (c *cycle) Error() string { return "loop" }
func (c *cycle) Unwrap() error { return c }

func TestContractCycle(t *testing.T) {
    done := make(chan string, 1)
    go func() { done <- subject.ContractTrace(&cycle{}) }()
    select {
    case value := <-done:
        require.Empty(t, value)
    case <-time.After(2*time.Second):
        t.Fatal("cyclic unwrap did not terminate")
    }
}
"""

_FATAL = """Expose ContractFatal(err error, transferID, folderID string, dst, src
abstract.ProviderType, output log.Logger). Route the normal fatal report into
the supplied logger. The caller uses the existing transfer_id and labels.dst_type,
labels.src_type, labels.category and labels.code fields. Use an empty folderID
until folder reporting is requested. Use github.com/transferia/transferia/pkg/abstract
and go.ytsaurus.tech/library/go/core/log."""

_FATAL_REFERENCE = r"""package errors

import (
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/pkg/abstract"
    "go.ytsaurus.tech/library/go/core/log"
    @IMPORTS@
)

func ContractTrace(err error) string { return ExtractShortStackTrace(err) }

func ContractFatal(err error, transferID, folderID string, dst, src abstract.ProviderType, output log.Logger) {
    @OUTPUT@
    LogFatalError(err, transferID, @FOLDER@dst, src)
}
"""

_PER_CALL = """previous := logger.OtelLog
    defer func() { logger.OtelLog = previous }()
    logger.OtelLog = output"""

_DEDICATED = """Expose ContractSetFatalLogger(output log.Logger) func(). It sets the fatal
destination independently of github.com/transferia/transferia/internal/logger.Log
and returns a function restoring the previous destination. Passing nil disables
fatal logging. ContractFatal with nil output uses this setting, and a non-nil
output overrides it for that call only. Keep normal and fatal records separate."""

_CONFIGURED = """if output != nil {
        restore := ContractSetFatalLogger(output)
        defer restore()
    }"""

_DEDICATED_REFERENCE = r"""
func ContractSetFatalLogger(output log.Logger) func() {
    previous := logger.FatalErrorLog
    if output == nil {
        output = &corezap.Logger{L: zap.NewNop()}
    }
    logger.FatalErrorLog = output
    return func() { logger.FatalErrorLog = previous }
}
"""

_ROUTING = r"""
func TestContractFatalRouting(t *testing.T) {
    ordinaryCore, ordinary := observer.New(zap.ErrorLevel)
    fatalCore, fatal := observer.New(zap.ErrorLevel)
    previous := logger.Log
    defer func() { logger.Log = previous }()
    logger.Log = &corezap.Logger{L: zap.New(ordinaryCore)}
    restore := subject.ContractSetFatalLogger(&corezap.Logger{L: zap.New(fatalCore)})
    defer restore()

    report := func(id string) {
        logger.Log.Error("ordinary " + id)
        subject.ContractFatal(leafFailure(), id, "@ID@", abstract.ProviderTypeMock, abstract.ProviderTypeNone, nil)
    }
    report("enabled")
    enable := subject.ContractSetFatalLogger(nil)
    report("disabled")
    enable()
    require.Len(t, fatalRecords(leafFailure()), 1)
    report("restored")

    normalRecords := ordinary.All()
    require.Len(t, normalRecords, 3)
    require.Equal(t, "ordinary enabled", normalRecords[0].Message)
    require.Equal(t, "ordinary disabled", normalRecords[1].Message)
    require.Equal(t, "ordinary restored", normalRecords[2].Message)
    fatalReports := fatal.All()
    require.Len(t, fatalReports, 2)
    require.Equal(t, "enabled", fatalReports[0].ContextMap()["transfer_id"])
    require.Equal(t, "restored", fatalReports[1].ContextMap()["transfer_id"])
}
"""

_FATAL_IMPORTS = r"""
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/errors/coded"
    "go.uber.org/zap"
    "go.uber.org/zap/zaptest/observer"
    corezap "go.ytsaurus.tech/library/go/core/log/zap"
"""

_FATAL_TESTS = r"""
func fatalRecords(err error) []observer.LoggedEntry {
    core, recorded := observer.New(zap.ErrorLevel)
    subject.ContractFatal(err, "tx-7", "@ID@", abstract.ProviderTypeMock, abstract.ProviderTypeNone,
        &corezap.Logger{L: zap.New(core)})
    return recorded.All()
}

func TestContractFatal(t *testing.T) {
    records := fatalRecords(leafFailure())
    require.Len(t, records, 1)
    require.Equal(t, "leafFailure", records[0].Message)
    fields := records[0].ContextMap()
    require.Equal(t, "tx-7", fields["transfer_id"])
    require.Equal(t, "Mock", fields["labels.dst_type"])
    require.Equal(t, "None", fields["labels.src_type"])
    require.Equal(t, "internal", fields["labels.category"])
    require.Equal(t, "unspecified", fields["labels.code"])
    @CHECK_FOLDER@
    code := coded.Register("contract", "fatal")
    records = fatalRecords(coded.Errorf(code, "failed"))
    require.Len(t, records, 1)
    require.Equal(t, code.ID(), records[0].ContextMap()["labels.code"])
    @CHECK_CODE@
}
"""

_MULTI = r"""
func TestContractIndependentFailures(t *testing.T) {
    first, second := coded.Register("contract", "first"), coded.Register("contract", "second")
    a := subject.CategorizedErrorf(categories.Source, "read: %w", coded.Errorf(first, "failed"))
    b := subject.CategorizedErrorf(categories.Target, "write failed")
    c := coded.Errorf(second, "send failed")
    var actual [][3]any
    for _, record := range fatalRecords(multierr.Combine(a, b, c)) {
        fields := record.ContextMap()
        actual = append(actual, [3]any{fields["labels.code"], fields["labels.category"], fields["error"]})
    }
    require.ElementsMatch(t, [][3]any{
        {first.ID(), "source", a.Error()}, {"unspecified", "target", b.Error()}, {second.ID(), "internal", c.Error()},
    }, actual)
}
"""

_PANIC = r"""
type brokenError struct{}

func (brokenError) Error() string { panic("formatting failed") }

type sliceError []string

func (e sliceError) Error() string { return e[0] }

func TestContractSafeFatal(t *testing.T) {
    require.Len(t, fatalRecords(sliceError{"failed"}), 1)
    records := fatalRecords(brokenError{})
    require.Len(t, records, 1)
    require.Equal(t, "internal", records[0].ContextMap()["labels.category"])
    @CHECK_FOLDER@
}
"""

_GUIDANCE = """In github.com/transferia/transferia/pkg/errors/coded expose
type LinkData struct { Text string; URL string }
func RegisterShortDescription(code Code, description string)
func RegisterLinkWithText(code Code, text string, url string)
func GetShortDescription(code Code) (string, bool)
func GetLinks(code Code) ([]LinkData, bool)
The bool reports whether guidance of that kind exists for this registered code.
Return the description and all labeled links in registration order. Preserve
ToTransferStatusMessage(err).Code.ID() and the NewPgConnPoolConfig entry point
from github.com/transferia/transferia/pkg/providers/postgres."""

_REGISTRY = r"""
func TestContractGuidance(t *testing.T) {
    code := coded.Register("contract", "guidance")
    coded.RegisterShortDescription(code, "Retry later")
    coded.RegisterLinkWithText(code, "First", "https://example.org/first")
    coded.RegisterLinkWithText(code, "Second", "https://example.org/second")
    description, ok := coded.GetShortDescription(code)
    require.True(t, ok)
    require.Equal(t, "Retry later", description)
    links, ok := coded.GetLinks(code)
    require.True(t, ok)
    require.Equal(t, []coded.LinkData{
        {Text: "First", URL: "https://example.org/first"},
        {Text: "Second", URL: "https://example.org/second"},
    }, links)
    failure := coded.Errorf(code, "retry")
    require.Equal(t, code.ID(), subject.ToTransferStatusMessage(failure).Code.ID())
}
"""

_CONNECT = r"""
func servePostgres(server net.Conn, serve func(*pgproto3.Backend)) {
    defer server.Close()
    _ = server.SetDeadline(time.Now().Add(5*time.Second))
    backend := pgproto3.NewBackend(pgproto3.NewChunkReader(server), server)
    if _, err := backend.ReceiveStartupMessage(); err == nil { serve(backend) }
}

func poolConfig(t *testing.T, serve func(*pgproto3.Backend)) *pgxpool.Config {
    t.Helper()
    config, err := pgxpool.ParseConfig("host=localhost port=5432 user=test dbname=test sslmode=disable")
    require.NoError(t, err)
    config.ConnConfig.PreferSimpleProtocol = true
    config.ConnConfig.DialFunc = func(context.Context, string, string) (net.Conn, error) {
        client, server := net.Pipe()
        go servePostgres(server, serve)
        return client, nil
    }
    return config
}

func rejectLogin(sqlstate string, message string) func(*pgproto3.Backend) {
    return func(backend *pgproto3.Backend) {
        if sqlstate == "" { return } // Drop the connection during startup.
        _ = backend.Send(&pgproto3.ErrorResponse{Severity: "FATAL", Code: sqlstate, Message: message})
    }
}

func poolFailure(t *testing.T, config *pgxpool.Config) error {
    t.Helper()
    ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
    defer cancel()
    pool, err := postgres.NewPgConnPoolConfig(ctx, config)
    if pool != nil { pool.Close() }
    require.Error(t, err)
    return err
}

func loginFailure(t *testing.T, sqlstate, message string) error {
    return poolFailure(t, poolConfig(t, rejectLogin(sqlstate, message)))
}

func TestContractLogin(t *testing.T) {
    for _, sqlstate := range []string{"28P01", "28000"} {
        err := loginFailure(t, sqlstate, "invalid password")
        require.Equal(t, "generic.invalid_credentials", subject.ToTransferStatusMessage(err).Code.ID())
    }
    @DATABASE@
    @DENIED@
}

func TestContractConnectionFailure(t *testing.T) {
    assertCode := func(cause error, expected string) {
        config := poolConfig(t, nil)
        config.ConnConfig.DialFunc = func(context.Context, string, string) (net.Conn, error) {
            return nil, xerrors.Errorf("connect: %w", cause)
        }
        require.Equal(t, expected, subject.ToTransferStatusMessage(poolFailure(t, config)).Code.ID())
    }
    assertCode(&net.DNSError{Err: "unknown host", Name: "db"}, "postgres.dns_resolution_failed")
    @CERTIFICATE@
}
"""

_DATABASE = r"""const missingCode = "@CODE@"
    require.Equal(t, missingCode, subject.ToTransferStatusMessage(loginFailure(t, "3D000", "missing")).Code.ID())

    t.Setenv("PGSSLMODE", "disable")
    host := func(sqlstate string) string {
        t.Helper()
        listener, err := net.Listen("tcp4", "localhost:0")
        require.NoError(t, err)
        t.Cleanup(func() { listener.Close() })
        go func() {
            conn, err := listener.Accept()
            if err == nil { servePostgres(conn, rejectLogin(sqlstate, "login failed")) }
        }()
        return listener.Addr().String()
    }
    for _, probes := range [][2]string{{"3D000", "3D000"}, {"", "3D000"}@MIXED@} {
        hosts := []string{host(probes[0]), host(probes[1])}
        cluster, err := pgha.NewFromHosts("test", "test", "test", hosts, 0, false)
        if cluster != nil { cluster.Close() }
        require.Error(t, err)
        require.Equal(t, missingCode, subject.ToTransferStatusMessage(err).Code.ID(), "host probes %v", probes)
    }"""

_QUERY_SERVER = r"""
func queryServer(failure *pgproto3.ErrorResponse) func(*pgproto3.Backend) {
    return func(backend *pgproto3.Backend) {
        _ = backend.Send(&pgproto3.AuthenticationOk{})
        _ = backend.Send(&pgproto3.ParameterStatus{Name: "client_encoding", Value: "UTF8"})
        _ = backend.Send(&pgproto3.ParameterStatus{Name: "standard_conforming_strings", Value: "on"})
        _ = backend.Send(&pgproto3.ReadyForQuery{TxStatus: 'I'})
        state := byte('I')
        for {
            message, err := backend.Receive()
            if err != nil { return }
            query, ok := message.(*pgproto3.Query)
            if !ok { return }
            sql := strings.ToLower(query.String)
            switch {
            case strings.Contains(sql, "version()"), strings.Contains(sql, "statement_timeout"):
                value := "PostgreSQL 15.0"
                if strings.Contains(sql, "statement_timeout") { value = "0" }
                field := pgproto3.FieldDescription{Name: []byte("version"), DataTypeOID: 25, DataTypeSize: -1}
                _ = backend.Send(&pgproto3.RowDescription{Fields: []pgproto3.FieldDescription{field}})
                _ = backend.Send(&pgproto3.DataRow{Values: [][]byte{[]byte(value)}})
                _ = backend.Send(&pgproto3.CommandComplete{CommandTag: []byte("SELECT 1")})
            case strings.Contains(sql, "pg_create_logical_replication_slot"), strings.Contains(sql, "pg_type"):
                state = 'E'
                _ = backend.Send(failure)
            default:
                if sql == "begin" { state = 'T' }
                if sql == "rollback" { state = 'I' }
                _ = backend.Send(&pgproto3.CommandComplete{CommandTag: []byte(strings.ToUpper(sql))})
            }
            _ = backend.Send(&pgproto3.ReadyForQuery{TxStatus: state})
        }
    }
}

"""

_SLOT = r"""
func TestContractCreateSlot(t *testing.T) {
    for _, test := range []struct{ sqlstate, message, code string }{
        {"42501", "permission denied to use replication slots", "postgres.replication_slot_permission_denied"},
        {"XX000", "cannot create slot", "postgres.replication_slot_create_failed"},
    } {
        failure := &pgproto3.ErrorResponse{Severity: "ERROR", Code: test.sqlstate, Message: test.message}
        pool, err := pgxpool.ConnectConfig(context.Background(), poolConfig(t, queryServer(failure)))
        require.NoError(t, err)
        src := &postgres.PgSource{}
        src.SlotID = "slot1"
        slot := postgres.NewNotTrackedSlot(pool, logger.Log, src)
        err = slot.Create()
        slot.Close()
        require.Error(t, err)
        require.Equal(t, test.code, subject.ToTransferStatusMessage(err).Code.ID())
    }
}

func TestContractMissingSlot(t *testing.T) {
    src := pgrecipe.RecipeSource(pgrecipe.WithPrefix(""))
    src.SlotID = "missing_contract_slot"
    metrics := stats.NewSourceStats(solomon.NewRegistry(solomon.NewRegistryOpts()))
    worker, err := postgres.NewSourceWrapper(src, "contract", nil, logger.Log, metrics, coordinator.NewFakeClient(), false)
    if worker != nil { worker.Stop() }
    require.Error(t, err)
    require.True(t, abstract.IsFatal(err))
    require.Equal(t, "@MISSING@", subject.ToTransferStatusMessage(err).Code.ID())
}
"""

_DDL = r"""
func TestContractApplyDDL(t *testing.T) {
    src := pgrecipe.RecipeSource(pgrecipe.WithPrefix(""))
    dst := pgrecipe.RecipeTarget(pgrecipe.WithPrefix(""))
    storage, err := postgres.NewStorage(dst.ToStorageParams())
    require.NoError(t, err)
    defer storage.Close()
    ctx := context.Background()
    _, err = storage.Conn.Exec(ctx, "CREATE TABLE public.contract_source (id int); CREATE SEQUENCE ddl_attempts; CREATE SEQUENCE ddl_prefix")
    require.NoError(t, err)
    src.WithDefaults()
    dst.WithDefaults()
    transfer := &model.Transfer{
        ID: "contract", Type: abstract.TransferTypeSnapshotOnly, Src: src, Dst: dst,
        Runtime: &abstract.LocalRuntime{Host: "localhost",
            ShardingUpload: abstract.ShardUploadParams{JobCount: 1, ProcessCount: 1}},
    }
    transfer.FillDependentFields()
    commands, err := postgres.ExtractPgDumpSchema(transfer)
    require.NoError(t, err)
    for _, command := range commands {
        if command.Name != "contract_source" || command.Typ != "TABLE" { continue }
        // Sequence increments survive a failed transaction and expose replayed commands.
        first := *command
        first.Body = "SELECT nextval('public.ddl_prefix')"
        commands = append(commands[:0], &first, command)
        for i, test := range []struct{ state, code string; attempts int }{
            {"42501", "postgres.ddl_permission_denied", 1},
            {"42704", "postgres.ddl_undefined_object", 1},
            {"55P03", "postgres.ddl_lock_timeout", 3},
        } {
            _, err := storage.Conn.Exec(ctx, "ALTER SEQUENCE public.ddl_attempts RESTART")
            require.NoError(t, err)
            command.Body = "DO $$ BEGIN PERFORM nextval('public.ddl_attempts'); " +
                "RAISE EXCEPTION 'apply' USING ERRCODE = '"+test.state+"'; END $$"
            start := time.Now()
            err = postgres.ApplyCommands(commands, *transfer, solomon.NewRegistry(solomon.NewRegistryOpts()), "TABLE")
            require.Error(t, err)
            require.Equal(t, test.code, subject.ToTransferStatusMessage(err).Code.ID())
            var attempts, prefix int
            require.NoError(t, storage.Conn.QueryRow(ctx, "SELECT last_value FROM public.ddl_attempts").Scan(&attempts))
            require.NoError(t, storage.Conn.QueryRow(ctx, "SELECT last_value FROM public.ddl_prefix").Scan(&prefix))
            require.Equal(t, test.attempts, attempts)
            require.Equal(t, i+1, prefix)
            if test.state == "55P03" { require.GreaterOrEqual(t, time.Since(start), 30*time.Second) }
        }
        return
    }
    t.Fatal("missing source table in dump")
}
"""

_SQLSTATE = """Expose ContractIsPgError(err error, code string) bool and
ContractAnyErrHasCode(errs []error, code string) bool. Match the SQLSTATE of a
wrapped *pgconn.PgError (github.com/jackc/pgconn) in one error or any error in the slice."""

_SQLSTATE_REFERENCE = r"""
func ContractIsPgError(err error, code string) bool {
    return pgerrors.IsPgError(err, pgerrors.PgErrorCode(code))
}

func ContractAnyErrHasCode(errs []error, code string) bool {
    return pgerrors.AnyErrHasCode(errs, pgerrors.PgErrorCode(code))
}
"""

_SHARED = r"""
func TestContractDriverClassification(t *testing.T) {
    failure := &pgconn.PgError{Code: "53300"}
    wrapped := xerrors.Errorf("pool: %w", failure)
    config := poolConfig(t, queryServer(&pgproto3.ErrorResponse{Code: failure.Code}))
    config.BeforeConnect = func(context.Context, *pgx.ConnConfig) error { return wrapped }
    require.Equal(t, "postgres.too_many_connections", subject.ToTransferStatusMessage(poolFailure(t, config)).Code.ID())
    require.True(t, subject.ContractIsPgError(wrapped, "53300"))
    require.False(t, subject.ContractIsPgError(wrapped, "28000"))
    require.True(t, subject.ContractAnyErrHasCode([]error{errors.New("other"), wrapped}, "53300"))
    require.False(t, subject.ContractAnyErrHasCode([]error{wrapped}, "28000"))
}
"""

_ATTACH = r"""
func TestContractTypeInitialization(t *testing.T) {
    failure := &pgproto3.ErrorResponse{Severity: "ERROR", Code: "53300", Message: "too many connections"}
    ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
    defer cancel()
    conn, err := pgx.ConnectConfig(ctx, poolConfig(t, queryServer(failure)).ConnConfig)
    require.NoError(t, err)
    defer conn.Close(ctx)
    err = postgres.MakeInitDataTypes()(ctx, conn)
    require.Error(t, err)
    require.Equal(t, "postgres.too_many_connections", subject.ToTransferStatusMessage(err).Code.ID())
}

func TestContractPreserveMessage(t *testing.T) {
    cause := errors.New("timeout")
    code := coded.Register("contract", "timeout")
    failure := coded.New(code, cause)
    require.Equal(t, cause.Error(), failure.Error())
    require.ErrorIs(t, failure, cause)
    require.Equal(t, code.ID(), subject.ToTransferStatusMessage(failure).Code.ID())
}
"""

_TRACE_REPEAT = r"""
func TestContractRepeatedWrappers(t *testing.T) {
    pool := xerrors.Errorf("%w", leafFailure())
    storage := xerrors.Errorf("%w", pool)
    failure := subject.CategorizedErrorf(categories.Source, "login: %w", storage)
    require.Contains(t, subject.ContractTrace(failure), "leafFailure")
}
"""

_GENERIC = r"""
func genericFailure[T any](value T) error { return xerrors.Errorf("value: %v", value) }

func TestContractGeneric(t *testing.T) {
    require.Equal(t, "genericFailure", subject.ContractTrace(genericFailure(17)))
}
"""

_WORKERS = r"""
func workerStatus(t *testing.T, payload []byte) *coordinator.StatusMessage {
    t.Helper()
    var received model.OperationWorker
    require.NoError(t, json.Unmarshal(payload, &received))
    return subject.ToTransferStatusMessage(model.AggregateWorkerErrors([]*model.OperationWorker{&received}, received.OperationID))
}

func TestContractWorkerStatus(t *testing.T) {
    failure := subject.CategorizedErrorf(categories.Source, "read: %w", errors.New("bad data"))
    code := coded.Register("contract", "worker")
    worker := model.NewOperationWorker()
    worker.OperationID = "op-17"
    worker.WorkerIndex = 42
    worker.SetErr(xerrors.Errorf("snapshot: %w", coded.New(code, failure)))
    payload, err := json.Marshal(worker)
    require.NoError(t, err)
    status := workerStatus(t, payload)
    require.Equal(t, code.ID(), status.Code.ID())
    require.Equal(t, []string{"source"}, status.Categories)
    require.Contains(t, status.Message, "op-17")
    require.Contains(t, status.Message, "42")
    require.Contains(t, status.Message, "bad data")
    status = workerStatus(t, []byte("{\"Err\":\"legacy error\"}"))
    require.Contains(t, status.Message, "legacy error")
    require.Equal(t, "unspecified", status.Code.ID())
}
"""

_SNAPSHOT = r"""
func TestContractSnapshotConnectionLimit(t *testing.T) {
    src := pgrecipe.RecipeSource(pgrecipe.WithPrefix(""))
    src.PreSteps = &postgres.PgDumpSteps{}
    dst := pgrecipe.RecipeTarget(pgrecipe.WithPrefix(""))
    transfer := &model.Transfer{
        ID: "snapshot", Type: abstract.TransferTypeSnapshotOnly, Src: src, Dst: dst,
        Runtime: &abstract.LocalRuntime{Host: "localhost",
            ShardingUpload: abstract.ShardUploadParams{JobCount: 2, ProcessCount: 3}},
    }
    registry := solomon.NewRegistry(solomon.NewRegistryOpts())
    provider, ok := providers.Source[providers.Activator](logger.Log, registry, coordinator.NewFakeClient(), transfer)
    require.True(t, ok)

    pool, err := postgres.MakeConnPoolFromSrc(src, logger.Log)
    require.NoError(t, err)
    defer pool.Close()
    ctx := context.Background()
    var originalLimit int
    require.NoError(t, pool.QueryRow(ctx, "SELECT rolconnlimit FROM pg_roles WHERE rolname = current_user").Scan(&originalLimit))
    setLimit := func(limit int) {
        t.Helper()
        _, err := pool.Exec(ctx, "ALTER ROLE CURRENT_USER CONNECTION LIMIT "+strconv.Itoa(limit))
        require.NoError(t, err)
    }
    defer setLimit(originalLimit)

    const tooMany = "postgres.too_many_connections"
    const tooLow = "postgres.connection_limit_too_low"
    wrapped := xerrors.Errorf("snapshot: %w", &pgconn.PgError{Code: "53300"})
    classified := coded.New(coded.Code(tooMany), errors.New("too many connections"))
    for _, test := range []struct {
        limit int
        cancelRead bool
        failure error
        expectedCode string
    }{
        {5, false, wrapped, tooLow},
        {5, false, classified, tooLow},
        {6, false, classified, tooMany},
        {-1, false, classified, tooMany},
        {5, true, classified, tooMany},
    } {
        setLimit(test.limit)
        snapshotCtx, cancel := context.WithCancel(ctx)
        callbacks := providers.NopActivateCallback
        callbacks.Upload = func(abstract.TableMap) error {
            // Cancel only after upload starts, so reading the low limit fails.
            if test.cancelRead { cancel() }
            return test.failure
        }
        err := provider.Activate(snapshotCtx, &model.TransferOperation{}, nil, callbacks)
        cancel()
        require.ErrorIs(t, err, test.failure)
        status := subject.ToTransferStatusMessage(err)
        require.Equal(t, test.expectedCode, status.Code.ID(), "limit=%d cancelRead=%t", test.limit, test.cancelRead)
        if test.expectedCode == tooLow {
            require.Regexp(t, "(?i)\\b(limit|maximum connections for this role)( is)?[\\s:=]+5\\b", status.Message)
            require.Regexp(t, "(?i)\\b(2\\s+workers|(workers|worker count)( is)?[\\s:=]+2)\\b", status.Message)
            require.Regexp(t, "(?i)\\b(3\\s+threads|threads( per worker)?( is)?[\\s:=]+3)\\b", status.Message)
        }
    }
}
"""

_QUERY = r"""
func TestContractQueryError(t *testing.T) {
    err := errors.New("query failed")
    require.Same(t, err, subject.ContractWrap(err))
}
"""

_LOCK = r"""
func TestContractLockTimeout(t *testing.T) {
    failure := &pgconn.PgError{Code: "55P03"}
    wrapped := subject.ContractWrap(xerrors.Errorf("query: %w", failure))
    require.Equal(t, "postgres.lock_timeout", subject.ToTransferStatusMessage(wrapped).Code.ID())
    code := coded.Register("contract", "specific")
    specific := subject.ContractWrap(coded.New(code, failure))
    require.Equal(t, code.ID(), subject.ToTransferStatusMessage(specific).Code.ID())
}
"""

_DENIAL = r"""
func TestContractLoginPriority(t *testing.T) {
    query := &pgconn.PgError{Code: "42501", Severity: "ERROR"}
    require.Equal(t, "unspecified", subject.ToTransferStatusMessage(subject.ContractWrap(query)).Code.ID())
}
"""

_CODES = {
    10: {"postgres.too_many_connections": "SQLSTATE 53300"},
    12: {
        "postgres.replication_slot_not_exist": "missing replication slot (fatal)",
        "postgres.replication_slot_permission_denied": "insufficient privileges to use replication slots",
        "postgres.replication_slot_create_failed": "other slot creation failures",
    },
    13: {"postgres.ssl_verify_failed": "x509 certificate verification failure"},
    16: {"postgres.replication_slot_not_exist_no_tm_aux": "missing slot without pg_tm_aux (fatal, takes precedence)"},
    18: {
        "postgres.ddl_permission_denied": "DDL 42501",
        "postgres.ddl_undefined_object": "DDL 42704",
        "postgres.ddl_lock_timeout": "DDL 55P03 after retries",
    },
    19: {"postgres.connection_limit_too_low": "snapshot 53300 with a confirmed role limit below workers × threads"},
    20: {"postgres.database_not_found": "login 3D000", "postgres.lock_timeout": "query 55P03"},
    21: {"generic.database_access_denied": "login 42501 or Odyssey user blocked 28000"},
}


def _registrations(codes):
    required = ", ".join(f'"{name}"' for name in codes)
    return r"""
func TestContractRegisteredCodes(t *testing.T) {
    available := map[string]coded.Code{}
    for _, code := range coded.All() {
        available[code.ID()] = code
    }
    for _, name := range []string{@CODES@} {
        code, ok := available[name]
        require.True(t, ok, name)
        failure := coded.Errorf(code, "failed")
        require.Equal(t, name, subject.ToTransferStatusMessage(failure).Code.ID())
    }
}
""".replace("@CODES@", required)


def _login_tests(number):
    missing = ""
    if number >= 11:
        name = "postgres.database_not_found" if number >= 20 else "generic.invalid_credentials"
        mixed = ', {"3D000", "28P01"}, {"28P01", "3D000"}' if number >= 20 else ""
        missing = _DATABASE.replace("@CODE@", name).replace("@MIXED@", mixed)
    denied = ""
    if number == 21:
        denied = """for _, err := range []error{
        loginFailure(t, "42501", "permission denied"),
        loginFailure(t, "28000", "odyssey: user blocked: account disabled"),
    } {
        require.Equal(t, "generic.database_access_denied", subject.ToTransferStatusMessage(err).Code.ID())
    }
    for _, probes := range [][2]string{{"42501", "28P01"}, {"28P01", "42501"}} {
        hosts := []string{host(probes[0]), host(probes[1])}
        cluster, err := pgha.NewFromHosts("test", "test", "test", hosts, 0, false)
        if cluster != nil { cluster.Close() }
        require.Error(t, err)
        require.Equal(t, "generic.database_access_denied", subject.ToTransferStatusMessage(err).Code.ID())
    }"""
    certificate = ""
    if number >= 13:
        certificate = 'assertCode(errors.New("x509: certificate signed by unknown authority"), "postgres.ssl_verify_failed")'
    return _CONNECT.replace("@DATABASE@", missing).replace("@DENIED@", denied).replace("@CERTIFICATE@", certificate)


def _fatal_tests(number):
    folder = 'require.Equal(t, "folder-1", records[0].ContextMap()["labels.folder_id"])' if number >= 14 else ""
    code = "require.Equal(t, code.ID(), records[0].Message)" if number >= 4 else ""
    tests = _FATAL_TESTS.replace("@CHECK_CODE@", code)
    if number >= 5:
        tests += _MULTI
    if number >= 6:
        tests += _ROUTING
    if number >= 7:
        tests += _PANIC
    return tests.replace("@CHECK_FOLDER@", folder).replace("@ID@", "folder-1" if number >= 14 else "")


def contract(number):
    call = _TRACE
    adapter = _REFERENCE
    adapter_imports = []
    imports = []
    tests = _TESTS
    if number >= 2:
        imports.append('"time"')
        tests += _CYCLE
    if number >= 3:
        call += "\n" + _FATAL
        adapter = _FATAL_REFERENCE.replace("@OUTPUT@", _PER_CALL if number < 6 else _CONFIGURED)
        adapter = adapter.replace("@FOLDER@", "folderID, " if number >= 14 else "")
        imports.append(_FATAL_IMPORTS)
        tests += _fatal_tests(number)
    if number >= 5:
        call += "\nReport the original cause of each fatal record in its error field as with log.Error."
        imports.append('"github.com/transferia/transferia/pkg/errors/categories"')
        imports.append('"github.com/transferia/transferia/library/go/core/xerrors/multierr"')
    if number >= 6:
        call += "\n" + _DEDICATED
        adapter_imports.extend(['"go.uber.org/zap"', 'corezap "go.ytsaurus.tech/library/go/core/log/zap"'])
        adapter += _DEDICATED_REFERENCE
        imports.append('"github.com/transferia/transferia/internal/logger"')
    if number >= 8:
        call += "\n" + _GUIDANCE
        imports.extend([
            '"context"', '"net"', '"github.com/jackc/pgproto3/v2"',
            '"github.com/jackc/pgx/v4/pgxpool"', '"github.com/transferia/transferia/pkg/providers/postgres"',
        ])
        tests += _REGISTRY + _login_tests(number)
    if number >= 9:
        tests += _TRACE_REPEAT
    if number >= 10:
        call += "\n" + _SQLSTATE
        adapter_imports.append('"github.com/transferia/transferia/pkg/providers/postgres/pgerrors"')
        adapter += _SQLSTATE_REFERENCE
        imports.extend(['"strings"', '"github.com/jackc/pgconn"', '"github.com/jackc/pgx/v4"'])
        codes = {code: meaning for step, entries in _CODES.items() if step <= number for code, meaning in entries.items()}
        call += "\nRegister these IDs in coded.All() and preserve them in ToTransferStatusMessage(err).Code.ID()."
        for code, meaning in codes.items():
            call += f"\n- {code} for {meaning}."
        tests += _QUERY_SERVER + _SHARED + _registrations(codes)
    if number >= 11:
        call += ("\nPreserve pgha.NewFromHosts(dbName, user, password, hosts, port, ssl) from "
                 "github.com/transferia/transferia/pkg/pgha. A failed login with 3D000 also determines "
                 "the code when the other host disconnects during startup.")
        imports.append('"github.com/transferia/transferia/pkg/pgha"')
    if number >= 12:
        call += ("\nExercise NewNotTrackedSlot(pool, logger, src).Create() and the existing "
                 "postgres.NewSourceWrapper on a PostgreSQL server without pg_tm_aux.")
        imports.extend([
            '"github.com/transferia/transferia/pkg/abstract/coordinator"',
            '"github.com/transferia/transferia/pkg/providers/postgres/pgrecipe"',
            '"github.com/transferia/transferia/library/go/core/metrics/solomon"',
            '"github.com/transferia/transferia/pkg/stats"',
        ])
        missing = "postgres.replication_slot_not_exist_no_tm_aux" if number >= 16 else "postgres.replication_slot_not_exist"
        tests += _SLOT.replace("@MISSING@", missing)
    if number >= 13:
        call += ("\nUse coded.New(code coded.Code, err error) coded.CodedError to attach a code "
                 "without changing the message or losing the cause. Preserve postgres.MakeInitDataTypes.")
        tests += _ATTACH
    if number >= 15:
        tests += _GENERIC
    if number >= 17:
        call += ("\nIn github.com/transferia/transferia/pkg/abstract/model support NewOperationWorker() *OperationWorker, "
                 "(*OperationWorker).SetErr(err error) and AggregateWorkerErrors(workers []*OperationWorker, "
                 "operationID string) error for the status path. The client calls json.Marshal and json.Unmarshal "
                 "on OperationWorker before aggregation. Keep the error code, category, worker index, operation ID and readable context "
                 "in the aggregated status. A legacy Err string alone has an unspecified code.")
        imports.extend(['"encoding/json"', '"github.com/transferia/transferia/pkg/abstract/model"'])
        tests += _WORKERS
    if number >= 18:
        call += ("\nPreserve the existing postgres.ExtractPgDumpSchema(transfer) and "
                 "postgres.ApplyCommands(commands, *transfer, registry, \"TABLE\") for the target DDL.")
        tests += _DDL
    if number >= 19:
        call += ("\nUse providers.Source[providers.Activator](logger, registry, coordinator, transfer) from "
                 "github.com/transferia/transferia/pkg/providers and provider.Activate(ctx, task, tables, callbacks). "
                 "For snapshot-only transfers callbacks.Upload may return a wrapped 53300 or an error already "
                 "coded postgres.too_many_connections. Read the current role's limit using ctx. "
                 "Preserve the cause and report the limit, workers and threads per worker in the status message "
                 "only when the limit is nonnegative and below their product. Keep the original code on read failure. "
                 "Use 'limit' or 'maximum connections for this role', 'workers' or 'worker count', and 'threads' "
                 "or 'threads per worker' before the respective numbers. Labels may use 'is', ':' or '='. "
                 "Counts may also be written as 'N workers' and 'N threads'.")
        imports.extend(['"strconv"', '"github.com/transferia/transferia/pkg/providers"'])
        tests += _SNAPSHOT + _QUERY
    if number == 19:
        call += "\nExpose ContractWrap(err error) error for query callers. Pass unknown errors through unchanged."
        adapter += "\nfunc ContractWrap(err error) error { return err }\n"
    if number >= 20:
        call += ("\nReuse ContractWrap(err error) error to classify query errors without replacing a specific code. "
                 "Pass unknown errors through unchanged. Across failed HA probes, 3D000 takes precedence over 28P01 "
                 "in either order.")
        adapter += "\nfunc ContractWrap(err error) error { return pgerrors.Wrap(err) }\n"
        tests += _LOCK
    if number == 21:
        call += "\nA fatal login 42501 takes precedence over 28P01 on HA. ContractWrap leaves a query-time 42501 unspecified."
        tests += _DENIAL
    adapter = adapter.replace("@IMPORTS@", "\n    ".join(adapter_imports))
    return call, adapter, tests.replace("@IMPORTS@", "\n    ".join(imports))
