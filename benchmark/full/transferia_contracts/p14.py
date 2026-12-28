"""S3 Replace through a controlled multipart client."""


def contract(number):
    multipart = """type DiagnosticMultipart interface {
	ListMultipartUploads(*s3.ListMultipartUploadsInput) (*s3.ListMultipartUploadsOutput, error)
	ListParts(*s3.ListPartsInput) (*s3.ListPartsOutput, error)
	ListObjectsV2(*s3.ListObjectsV2Input) (*s3.ListObjectsV2Output, error)
	DeleteObjects(*s3.DeleteObjectsInput) (*s3.DeleteObjectsOutput, error)
	CompleteMultipartUpload(*s3.CompleteMultipartUploadInput) (*s3.CompleteMultipartUploadOutput, error)
	DeleteObject(*s3.DeleteObjectInput) (*s3.DeleteObjectOutput, error)
	AbortMultipartUpload(*s3.AbortMultipartUploadInput) (*s3.AbortMultipartUploadOutput, error)
	Upload(*s3manager.UploadInput) (*s3manager.UploadOutput, error)
}"""
    interface = f"""Provide func DiagnosticReplace(store DiagnosticMultipart, bucket, prefix, operation string) error
in the sink package. Use github.com/aws/aws-sdk-go/service/s3 and its s3manager subpackage.
Declare the following interface, including the single-argument Upload method.

{multipart}

DeleteObject, AbortMultipartUpload and Upload are unused here. Use the same replacement path as
snapshot delivery. Match the operation timestamp in pending upload keys.
Follow both upload and part page markers. Delete old objects under affected directories before completing
any upload. Leave other directories and other operations alone. Return failures to the caller."""
    adapter = f"""package sink

import (
	s3 "github.com/aws/aws-sdk-go/service/s3"
	"github.com/aws/aws-sdk-go/service/s3/s3manager"
	"github.com/transferia/transferia/internal/logger"
)

{multipart}

func DiagnosticReplace(store DiagnosticMultipart, bucket, prefix, operation string) error {{
	return replaceUploads(logger.Log, store, bucket, prefix, operation)
}}
"""
    tests = r"""package sink_test

import (
	"errors"
	"fmt"
	"maps"
	"strings"
	"sync"
	"testing"

	sink "$MODULE"
	"github.com/aws/aws-sdk-go/aws"
	s3 "github.com/aws/aws-sdk-go/service/s3"
	"github.com/aws/aws-sdk-go/service/s3/s3manager"
	"github.com/stretchr/testify/require"
)

type store struct {
	mu        sync.Mutex
	objects   map[string]bool
	completed map[string][]completedPart
	failure   error
}

type completedPart struct {
	number int64
	etag   string
}

func newCompletedPart(part *s3.CompletedPart) completedPart {
	return completedPart{number: aws.Int64Value(part.PartNumber), etag: aws.StringValue(part.ETag)}
}

var uploadKeys = map[string]string{
	"one":   "root/a/part-1700-a",
	"two":   "root/b/part-1700-b",
	"other": "root/c/part-1800-c",
}

func matchesUpload(id *string, key *string) bool {
	expected, ok := uploadKeys[aws.StringValue(id)]
	return ok && aws.StringValue(key) == expected
}

func (s *store) DeleteObject(*s3.DeleteObjectInput) (*s3.DeleteObjectOutput, error) {
	return nil, errors.New("unexpected single delete")
}

func (s *store) AbortMultipartUpload(*s3.AbortMultipartUploadInput) (*s3.AbortMultipartUploadOutput, error) {
	return nil, errors.New("unexpected abort")
}

func (s *store) Upload(*s3manager.UploadInput) (*s3manager.UploadOutput, error) {
	return nil, errors.New("unexpected upload")
}

func (s *store) ListMultipartUploads(in *s3.ListMultipartUploadsInput) (*s3.ListMultipartUploadsOutput, error) {
	if aws.StringValue(in.KeyMarker) == "" {
		return &s3.ListMultipartUploadsOutput{
			IsTruncated: aws.Bool(true), NextKeyMarker: aws.String("a"), NextUploadIdMarker: aws.String("one"),
			Uploads: []*s3.MultipartUpload{
				{Key: aws.String(uploadKeys["one"]), UploadId: aws.String("one")},
				{Key: aws.String(uploadKeys["other"]), UploadId: aws.String("other")},
			},
		}, nil
	}
	if aws.StringValue(in.KeyMarker) != "a" || aws.StringValue(in.UploadIdMarker) != "one" {
		return nil, errors.New("wrong multipart markers")
	}
	return &s3.ListMultipartUploadsOutput{Uploads: []*s3.MultipartUpload{
		{Key: aws.String(uploadKeys["two"]), UploadId: aws.String("two")},
	}}, nil
}

func (s *store) ListParts(in *s3.ListPartsInput) (*s3.ListPartsOutput, error) {
	if !matchesUpload(in.UploadId, in.Key) {
		return nil, errors.New("list parts for unknown upload")
	}
	n := aws.Int64Value(in.PartNumberMarker) + 1
	etag := fmt.Sprintf("%s-%d", aws.StringValue(in.UploadId), n)
	return &s3.ListPartsOutput{
		Parts:       []*s3.Part{{ETag: aws.String(etag), PartNumber: aws.Int64(n)}},
		IsTruncated: aws.Bool(n == 1), NextPartNumberMarker: aws.Int64(n),
	}, nil
}

func (s *store) ListObjectsV2(in *s3.ListObjectsV2Input) (*s3.ListObjectsV2Output, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	var objects []*s3.Object
	for key := range s.objects {
		if strings.HasPrefix(key, aws.StringValue(in.Prefix)) {
			objects = append(objects, &s3.Object{Key: aws.String(key)})
		}
	}
	return &s3.ListObjectsV2Output{Contents: objects}, nil
}

func (s *store) DeleteObjects(in *s3.DeleteObjectsInput) (*s3.DeleteObjectsOutput, error) {
	if s.failure != nil {
		return nil, s.failure
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, object := range in.Delete.Objects {
		delete(s.objects, aws.StringValue(object.Key))
	}
	return &s3.DeleteObjectsOutput{}, nil
}

func (s *store) CompleteMultipartUpload(in *s3.CompleteMultipartUploadInput) (*s3.CompleteMultipartUploadOutput, error) {
	if !matchesUpload(in.UploadId, in.Key) {
		return nil, errors.New("complete unknown upload")
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.objects["root/a/old"] || s.objects["root/b/old"] {
		return nil, errors.New("published before cleanup")
	}
	var parts []completedPart
	for _, part := range in.MultipartUpload.Parts {
		parts = append(parts, newCompletedPart(part))
	}
	s.completed[aws.StringValue(in.UploadId)] = parts
	return &s3.CompleteMultipartUploadOutput{}, nil
}

func TestContractReplace(t *testing.T) {
	for _, fail := range []bool{false, true} {
		s := &store{
			objects:   map[string]bool{"root/a/old": true, "root/b/old": true, "root/c/keep": true},
			completed: make(map[string][]completedPart),
		}
		if fail {
			s.failure = errors.New("delete denied")
		}
		err := sink.DiagnosticReplace(s, "store", "root/", "1700")
		s.mu.Lock()
		objects := maps.Clone(s.objects)
		completed := maps.Clone(s.completed)
		s.mu.Unlock()
		if fail {
			require.Error(t, err)
			require.Empty(t, completed)
			continue
		}
		require.NoError(t, err)
		require.Equal(t, map[string]bool{"root/c/keep": true}, objects)
		require.Equal(t, map[string][]completedPart{
			"one": {{1, "one-1"}, {2, "one-2"}},
			"two": {{1, "two-1"}, {2, "two-2"}},
		}, completed)
	}
}
"""
    return interface, adapter, tests
