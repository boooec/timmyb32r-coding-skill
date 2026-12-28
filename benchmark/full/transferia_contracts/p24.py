"""Inspect statements sent to the destination without a database."""


def contract(number):
    return (
        """Expose SplitTableDDL(database, table, sqlMode, ddl string) (create string, indexes, foreignKeys
[]string, err error). Return executable SQL for the table alone and separate statements for the
secondary indexes and foreign keys. The input is SHOW CREATE TABLE output for the named table.""",
        """package schemacopy

func SplitTableDDL(database, table, sqlMode, ddl string) (string, []string, []string, error) {
    parsed, err := newTableDDLParser(sqlMode).parseTableDDL(statementID{Namespace: database, Name: table}, ddl)
    if err != nil {
        return "", nil, nil, err
    }
    return parsed.table, parsed.indexes, parsed.constraints, nil
}
""",
        r"""package schemacopy_test

import (
    "testing"

    "github.com/pingcap/parser"
    "github.com/pingcap/parser/ast"
    "github.com/pingcap/parser/mysql"
    _ "github.com/pingcap/parser/test_driver"
    "github.com/stretchr/testify/require"
    schema "$MODULE"
)

func parseDDL(t *testing.T, sql string, mode mysql.SQLMode) ast.StmtNode {
    t.Helper()
    p := parser.New()
    p.SetSQLMode(mode)
    statement, err := p.ParseOneStmt(sql, "", "")
    require.NoError(t, err)
    return statement
}

func requireTable(t *testing.T, target *ast.TableName, database, table string) {
    t.Helper()
    require.Equal(t, table, target.Name.O)
    require.Contains(t, []string{"", database}, target.Schema.O)
}

func addedKey(t *testing.T, statement ast.StmtNode, database, table string) *ast.Constraint {
    t.Helper()
    var key *ast.Constraint
    switch stmt := statement.(type) {
    case *ast.CreateIndexStmt:
        requireTable(t, stmt.Table, database, table)
        require.Equal(t, ast.IndexKeyTypeNone, stmt.KeyType)
        return &ast.Constraint{Tp: ast.ConstraintIndex, Name: stmt.IndexName, Keys: stmt.IndexPartSpecifications}
    case *ast.AlterTableStmt:
        requireTable(t, stmt.Table, database, table)
        for _, spec := range stmt.Specs {
            if spec.Tp == ast.AlterTableAlgorithm || spec.Tp == ast.AlterTableLock {
                continue
            }
            require.Equal(t, ast.AlterTableAddConstraint, spec.Tp)
            require.Nil(t, key)
            key = spec.Constraint
        }
    default:
        t.Fatalf("expected a statement adding a key, got %T", statement)
    }
    require.NotNil(t, key)
    return key
}

func requireIndex(t *testing.T, key *ast.Constraint, name string, column string) {
    t.Helper()
    require.Contains(t, []ast.ConstraintType{ast.ConstraintIndex, ast.ConstraintKey}, key.Tp)
    require.Equal(t, name, key.Name)
    require.Len(t, key.Keys, 1)
    require.Equal(t, column, key.Keys[0].Column.Name.O)
}

func TestContractCopyPhases(t *testing.T) {
    const ddl = "CREATE TABLE orders (id BIGINT AUTO_INCREMENT, parent BIGINT, note VARCHAR(40) DEFAULT 'a,b)', " +
        "PRIMARY KEY (id), KEY by_parent (parent), CONSTRAINT parent_fk FOREIGN KEY (parent) REFERENCES parent(id)) ENGINE=InnoDB"
    create, indexes, keys, err := schema.SplitTableDDL("sales", "orders", "", ddl)
    require.NoError(t, err)
    table := parseDDL(t, create, 0).(*ast.CreateTableStmt)
    requireTable(t, table.Table, "sales", "orders")
    require.Len(t, table.Cols, 3)
    auto, primary, defaultValue := false, false, ""
    for _, col := range table.Cols {
        for _, option := range col.Options {
            switch option.Tp {
            case ast.ColumnOptionAutoIncrement:
                auto = col.Name.Name.O == "id"
            case ast.ColumnOptionPrimaryKey:
                primary = col.Name.Name.O == "id"
            case ast.ColumnOptionDefaultValue:
                if col.Name.Name.O == "note" {
                    defaultValue = option.Expr.(ast.ValueExpr).GetString()
                }
            }
        }
    }
    for _, key := range table.Constraints {
        require.Equal(t, ast.ConstraintPrimaryKey, key.Tp)
        require.Len(t, key.Keys, 1)
        primary = key.Keys[0].Column.Name.O == "id"
    }
    require.True(t, auto && primary)
    require.Equal(t, "a,b)", defaultValue)
    require.Len(t, indexes, 1)
    require.Len(t, keys, 1)
    requireIndex(t, addedKey(t, parseDDL(t, indexes[0], 0), "sales", "orders"), "by_parent", "parent")
    foreign := addedKey(t, parseDDL(t, keys[0], 0), "sales", "orders")
    require.Equal(t, ast.ConstraintForeignKey, foreign.Tp)
    require.Equal(t, "parent_fk", foreign.Name)
    require.Len(t, foreign.Keys, 1)
    require.Equal(t, "parent", foreign.Keys[0].Column.Name.O)
    requireTable(t, foreign.Refer.Table, "sales", "parent")
    require.Len(t, foreign.Refer.IndexPartSpecifications, 1)
    require.Equal(t, "id", foreign.Refer.IndexPartSpecifications[0].Column.Name.O)
}

func TestContractQuotedNames(t *testing.T) {
    create, indexes, keys, err := schema.SplitTableDDL("db", "t", "ANSI_QUOTES", `CREATE TABLE "t" ("a,b" INT, KEY "idx" ("a,b"))`)
    require.NoError(t, err)
    table := parseDDL(t, create, mysql.ModeANSIQuotes).(*ast.CreateTableStmt)
    requireTable(t, table.Table, "db", "t")
    require.Len(t, table.Cols, 1)
    require.Equal(t, "a,b", table.Cols[0].Name.Name.O)
    require.Empty(t, table.Constraints)
    require.Len(t, indexes, 1)
    requireIndex(t, addedKey(t, parseDDL(t, indexes[0], mysql.ModeANSIQuotes), "db", "t"), "idx", "a,b")
    require.Empty(t, keys)
    _, _, _, err = schema.SplitTableDDL("db", "t", "", "CREATE TABLE t (a INT")
    require.Error(t, err)
}
""",
    )
