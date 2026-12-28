"""Observe S3 scheduling through timestamp operations and a partition handoff."""


def contract(number):
    interface = """In ordered_multimap provide func DiagnosticIndex() DiagnosticFileIndex for the real index.
DiagnosticFileIndex has methods Add(int64,string) error, Keys() []int64,
Get(int64) ([]string,error), GetKeyByValue(string) (int64,error), RemoveLessThan(int64),
Serialize() ([]byte,error), Deserialize([]byte) error. Timestamps are nanoseconds. Retain all distinct
filenames at a timestamp, return keys in increasing order and drop reverse mappings upon cleanup.
For handoff use package github.com/transferia/transferia/pkg/providers/s3/s3util/synthetic_partition
with func NewSyntheticPartition(id int, overlap time.Duration) *SyntheticPartition and its methods
BeforeListing() error, AddIfNew(*file.File) (bool,error), AfterListing(), Files() []file.File,
Commit(string) error, LastCommittedStateToString() string, LastCommittedStateFromString(string) error.
Use file.File from the sibling file package with exported FileName string and LastModifiedNS int64.
Files returns pending objects in timestamp order. The state methods transfer the committed window to
another worker. A committed filename must not reappear after handoff."""
    adapter = r"""package ordered_multimap

type DiagnosticFileIndex interface {
	Add(int64, string) error
	Keys() []int64
	Get(int64) ([]string, error)
	GetKeyByValue(string) (int64, error)
	RemoveLessThan(int64)
	Serialize() ([]byte, error)
	Deserialize([]byte) error
}

func DiagnosticIndex() DiagnosticFileIndex {
	return NewOrderedMultimap()
}
"""
    tests = r"""package ordered_multimap_test

import (
	"testing"
	"time"

	index "$MODULE"
	"github.com/stretchr/testify/require"
	"github.com/transferia/transferia/pkg/providers/s3/s3util/file"
	"github.com/transferia/transferia/pkg/providers/s3/s3util/synthetic_partition"
)

func TestContractIndex(t *testing.T) {
	first := index.DiagnosticIndex()
	require.NoError(t, first.Add(20, "a"))
	require.NoError(t, first.Add(10, "b"))
	require.NoError(t, first.Add(20, "c"))
	encoded, err := first.Serialize()
	require.NoError(t, err)
	second := index.DiagnosticIndex()
	require.NoError(t, second.Deserialize(encoded))
	require.Equal(t, []int64{10, 20}, second.Keys())
	names, err := second.Get(20)
	require.NoError(t, err)
	require.ElementsMatch(t, []string{"a", "c"}, names)
	second.RemoveLessThan(20)
	require.Equal(t, []int64{20}, second.Keys())
	_, err = second.GetKeyByValue("b")
	require.Error(t, err)
	key, err := second.GetKeyByValue("c")
	require.NoError(t, err)
	require.Equal(t, int64(20), key)
}

func TestContractHandoff(t *testing.T) {
	first := synthetic_partition.NewSyntheticPartition(3, time.Minute)
	require.NoError(t, first.BeforeListing())
	for _, name := range []string{"later", "earlier"} {
		stamp := int64(200)
		if name == "earlier" {
			stamp = 100
		}
		added, err := first.AddIfNew(&file.File{FileName: name, LastModifiedNS: stamp})
		require.NoError(t, err)
		require.True(t, added)
	}
	first.AfterListing()
	require.Len(t, first.Files(), 2)
	require.Equal(t, "earlier", first.Files()[0].FileName)
	require.Equal(t, "later", first.Files()[1].FileName)
	require.NoError(t, first.Commit("earlier"))
	require.Len(t, first.Files(), 1)
	require.Equal(t, "later", first.Files()[0].FileName)
	require.NoError(t, first.Commit("later"))
	require.Empty(t, first.Files())

	next := synthetic_partition.NewSyntheticPartition(3, time.Minute)
	require.NoError(t, next.LastCommittedStateFromString(first.LastCommittedStateToString()))
	require.NoError(t, next.BeforeListing())
	added, err := next.AddIfNew(&file.File{FileName: "earlier", LastModifiedNS: 100})
	require.NoError(t, err)
	require.False(t, added)
	added, err = next.AddIfNew(&file.File{FileName: "late", LastModifiedNS: 150})
	require.NoError(t, err)
	require.True(t, added)
	next.AfterListing()
	require.Len(t, next.Files(), 1)
	require.Equal(t, "late", next.Files()[0].FileName)
}
"""
    return interface, adapter, tests
