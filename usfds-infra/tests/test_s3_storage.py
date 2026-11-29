import tempfile
import unittest
from pathlib import Path

from moto import mock_aws

from usfds_infra.storage.local_storage import LocalFileStorage
from usfds_infra.storage.s3_storage import S3FileStorage


# DEPRECATED: hand-written _FakeClientError / _FakeS3Client drifted from S3FileStorage (ISS-024);
# replaced by moto, which emulates the real boto3 S3 API in-process (no network, no Docker).
# class _FakeClientError(Exception):
# 	def __init__(self, response, operation_name):
# 		super().__init__(operation_name)
# 		self.response = response
#
#
#
# class _FakeS3Client:
# 	"""Minimal in-memory stand-in for a boto3 S3 client (no network, no Docker)."""
#
# 	def __init__(self):
# 		self.objects = {}
#
# 	def head_bucket(self, Bucket):
# 		return {}
#
# 	def put_object(self, Bucket, Key, Body):
# 		self.objects[Key] = Body
#
# 	def get_object(self, Bucket, Key):
# 		if Key not in self.objects:
# 			raise _FakeClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
# 		body = self.objects[Key]
# 		return {"Body": type("B", (), {"read": lambda self_: body})()}
#
# 	def head_object(self, Bucket, Key):
# 		if Key not in self.objects:
# 			raise _FakeClientError({"Error": {"Code": "404"}}, "HeadObject")
# 		return {"ContentLength": len(self.objects[Key])}
#
# 	def delete_object(self, Bucket, Key):
# 		self.objects.pop(Key, None)
#
# 	def copy_object(self, Bucket, CopySource, Key):
# 		self.objects[Key] = self.objects[CopySource["Key"]]
#
# 	def generate_presigned_url(self, ClientMethod, Params, ExpiresIn):
# 		return f"http://localhost:9000/{Params['Bucket']}/{Params['Key']}?method={ClientMethod}&exp={ExpiresIn}"
#
# 	def get_paginator(self, name):
# 		objects = self.objects
#
# 		class _Paginator:
# 			def paginate(self_, Bucket, Prefix):
# 				return [{"Contents": [{"Key": k} for k in objects if k.startswith(Prefix)]}]
#
# 		return _Paginator()




class TestS3FileStorage(unittest.TestCase):
	def setUp(self):
		self._mock = mock_aws()
		self._mock.start()
		self.addCleanup(self._mock.stop)
		self.storage = S3FileStorage(bucket="usfds", access_key="test", secret_key="test", region="us-east-1")

	def test_round_trip_returns_key_and_missing_raises(self):
		key = self.storage.save_bytes("/models/m1/run1/model.joblib", b"abc")
		self.assertEqual(key, "models/m1/run1/model.joblib")
		self.assertTrue(self.storage.exists(key))
		self.assertEqual(self.storage.read_bytes(key), b"abc")
		self.assertEqual(self.storage.get_file_size(key), 3)
		with self.assertRaises(FileNotFoundError):
			self.storage.read_bytes("models/none.bin")

	def test_delete_prefix_does_not_touch_sibling_prefix(self):
		self.storage.save_bytes("datasets/a/raw.csv", b"1")
		self.storage.save_bytes("datasets/ab/raw.csv", b"2")
		self.assertTrue(self.storage.delete("datasets/a"))
		self.assertFalse(self.storage.exists("datasets/a/raw.csv"))
		self.assertTrue(self.storage.exists("datasets/ab/raw.csv"))

	def test_save_file_from_s3_key_and_presigned_urls(self):
		self.storage.save_bytes("uploads/dataset_raw/global/u1/raw.csv", b"a,b\n1,2\n")
		copied_key = self.storage.save_file(
			"uploads/dataset_raw/global/u1/raw.csv",
			"datasets/d1/raw/raw.csv",
		)
		self.assertEqual(copied_key, "datasets/d1/raw/raw.csv")
		self.assertEqual(self.storage.read_bytes(copied_key), b"a,b\n1,2\n")

		put_url = self.storage.generate_presigned_upload_url("uploads/test.csv", content_type="text/csv", expires_in=600)
		self.assertIn("/usfds/uploads/test.csv?", put_url)
		self.assertIn("X-Amz-Expires=600", put_url)

		get_url = self.storage.generate_presigned_download_url(copied_key, filename="export.csv", expires_in=600)
		self.assertIn("/usfds/datasets/d1/raw/raw.csv?", get_url)
		self.assertIn("export.csv", get_url)

	def test_storage_open_local_path_and_upload_file_local_and_s3(self):
		with tempfile.TemporaryDirectory() as tmp:
			src = Path(tmp) / "src.parquet"
			src.write_bytes(b"PAR1-fake")
			local = LocalFileStorage(Path(tmp) / "store")

			for storage in (local, self.storage):
				key = storage.upload_file(src, "warehouse/p1/fact_transactions/job_a.parquet")
				self.assertTrue(storage.exists(key))
				self.assertEqual(storage.read_bytes(key), b"PAR1-fake")

			with local.open_local_path("warehouse/p1/fact_transactions/job_a.parquet") as path:
				# Local filesystem: zero-copy, the stored file itself.
				self.assertEqual(path, local.get_absolute_path("warehouse/p1/fact_transactions/job_a.parquet"))

			with self.storage.open_local_path("warehouse/p1/fact_transactions/job_a.parquet") as s3_path:
				self.assertEqual(Path(s3_path).read_bytes(), b"PAR1-fake")
			# S3: downloaded to a temp file that is removed when the block exits.
			self.assertFalse(Path(s3_path).exists())

			with self.assertRaises(FileNotFoundError):
				with self.storage.open_local_path("warehouse/none.parquet"):
					pass
			with self.assertRaises(FileNotFoundError):
				with local.open_local_path("warehouse/none.parquet"):
					pass

	def test_ensure_bucket_configures_uploads_1day_lifecycle(self):
		"""ISS-004: ensure_bucket attaches an idempotent 1-day expiration rule on uploads/."""
		self.storage.ensure_bucket()
		lifecycle = self.storage._client.get_bucket_lifecycle_configuration(Bucket=self.storage.bucket)
		rules = lifecycle.get("Rules", [])
		upload_rules = [
			r for r in rules
			if r.get("Filter", {}).get("Prefix") == "uploads/"
			or r.get("Prefix") == "uploads/"
		]
		self.assertEqual(len(upload_rules), 1)
		self.assertEqual(upload_rules[0]["Status"], "Enabled")
		self.assertEqual(upload_rules[0]["Expiration"]["Days"], 1)

		# Idempotent second ensure_bucket() call preserves the rule cleanly
		self.storage.ensure_bucket()
		lifecycle_after = self.storage._client.get_bucket_lifecycle_configuration(Bucket=self.storage.bucket)
		self.assertEqual(len(lifecycle_after.get("Rules", [])), len(rules))


if __name__ == "__main__":
	unittest.main()
