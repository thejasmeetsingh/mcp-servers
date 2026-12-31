import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tools  # noqa: E402
import utils  # noqa: E402


class FakeS3Client:
    def __init__(self):
        self.put_calls = []
        self.download_calls = []

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)

    def download_fileobj(self, bucket, key, fileobj):
        self.download_calls.append((bucket, key))
        fileobj.write(b"downloaded-bytes")


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    directory = tmp_path / "data"
    directory.mkdir()
    monkeypatch.setattr(utils, "DATA_DIRECTORY", str(directory))
    return directory


@pytest.fixture
def fake_ctx():
    client = FakeS3Client()
    return SimpleNamespace(
        request_context=SimpleNamespace(lifespan_context=client)
    ), client


def test_resolve_data_path_allows_plain_filename(data_dir):
    resolved = utils.resolve_data_path("report.pdf")
    assert resolved == os.path.realpath(os.path.join(data_dir, "report.pdf"))


def test_resolve_data_path_allows_nested_relative_path(data_dir):
    resolved = utils.resolve_data_path(os.path.join("sub", "report.pdf"))
    assert os.path.commonpath([str(data_dir), resolved]) == str(data_dir)


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        ".",
        "..",
        "/etc/passwd",
        "../../etc/passwd",
        os.path.join("..", "..", "etc", "passwd"),
        os.path.join("sub", "..", "..", "outside.txt"),
        "evil\x00.txt",
    ],
)
def test_resolve_data_path_rejects_escapes(data_dir, bad_name):
    with pytest.raises(ValueError):
        utils.resolve_data_path(bad_name)


@pytest.mark.skipif(
    os.name != "nt",
    reason="Windows-style absolute paths are ordinary relative filenames on POSIX",
)
def test_resolve_data_path_rejects_windows_absolute_path(data_dir):
    with pytest.raises(ValueError):
        utils.resolve_data_path("C:\\Windows\\System32\\drivers\\etc\\hosts")


def test_resolve_data_path_rejects_symlink_escape(data_dir, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    link = data_dir / "link.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted on this platform")
    with pytest.raises(ValueError):
        utils.resolve_data_path("link.txt")


def test_upload_file_rejects_traversal_before_s3_call(data_dir, fake_ctx):
    ctx, client = fake_ctx
    with pytest.raises(ValueError):
        asyncio.run(tools.upload_file(ctx, "bucket", "/etc/passwd"))
    with pytest.raises(ValueError):
        asyncio.run(tools.upload_file(ctx, "bucket", "../../etc/passwd"))
    assert client.put_calls == []


def test_upload_file_uploads_valid_file(data_dir, fake_ctx):
    (data_dir / "report.txt").write_text("hello")
    ctx, client = fake_ctx
    message = asyncio.run(tools.upload_file(ctx, "bucket", "report.txt"))
    assert "uploaded successfully" in message
    assert len(client.put_calls) == 1
    assert client.put_calls[0]["Bucket"] == "bucket"
    assert client.put_calls[0]["Key"].startswith("report-")
    assert client.put_calls[0]["Key"].endswith(".txt")


def test_download_file_strips_traversal_from_key(data_dir, fake_ctx, tmp_path):
    ctx, client = fake_ctx
    asyncio.run(tools.download_file(ctx, "bucket", "../../etc/passwd"))
    assert client.download_calls == [("bucket", "../../etc/passwd")]
    assert (data_dir / "passwd").read_bytes() == b"downloaded-bytes"
    assert not (tmp_path / "etc").exists()


def test_download_file_rejects_key_without_safe_basename(data_dir, fake_ctx):
    ctx, client = fake_ctx
    with pytest.raises(tools.S3ClientError):
        asyncio.run(tools.download_file(ctx, "bucket", ".."))
    with pytest.raises(tools.S3ClientError):
        asyncio.run(tools.download_file(ctx, "bucket", "folder/"))
    assert client.download_calls == []
