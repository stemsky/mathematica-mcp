"""Tests for server-side PNG validation (_is_valid_png, _attach_image_if_valid)."""

from __future__ import annotations

import os
import tempfile

import pytest

from mathematica_mcp.mcp_compat import ToolError


class TestIsValidPng:
    def test_valid_png_file(self):
        from mathematica_mcp.server import _is_valid_png

        fd, path = tempfile.mkstemp(suffix=".png")
        # Write valid PNG header + minimal data
        os.write(fd, b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)
        os.close(fd)

        assert _is_valid_png(path) is True
        os.remove(path)

    def test_empty_file_rejected(self):
        from mathematica_mcp.server import _is_valid_png

        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)

        assert _is_valid_png(path) is False
        os.remove(path)

    def test_nonexistent_file_rejected(self):
        from mathematica_mcp.server import _is_valid_png

        assert _is_valid_png("/tmp/does_not_exist_12345.png") is False

    def test_wrong_magic_bytes_rejected(self):
        from mathematica_mcp.server import _is_valid_png

        fd, path = tempfile.mkstemp(suffix=".png")
        os.write(fd, b"NOT A PNG FILE CONTENT HERE")
        os.close(fd)

        assert _is_valid_png(path) is False
        os.remove(path)

    def test_too_short_file_rejected(self):
        from mathematica_mcp.server import _is_valid_png

        fd, path = tempfile.mkstemp(suffix=".png")
        os.write(fd, b"\x89PNG")  # Only 4 bytes, need 8
        os.close(fd)

        assert _is_valid_png(path) is False
        os.remove(path)

    def test_jpeg_file_rejected(self):
        from mathematica_mcp.server import _is_valid_png

        fd, path = tempfile.mkstemp(suffix=".png")
        os.write(fd, b"\xff\xd8\xff\xe0" + b"\x00" * 100)  # JPEG magic
        os.close(fd)

        assert _is_valid_png(path) is False
        os.remove(path)


class TestAttachImageIfValid:
    def test_valid_png_attached(self):
        from mathematica_mcp.server import _attach_image_if_valid

        fd, path = tempfile.mkstemp(suffix=".png")
        os.write(fd, b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)
        os.close(fd)

        result = {"is_graphics": True, "image_path": path, "output": "Graphics[...]"}
        _attach_image_if_valid(result)

        assert result["rendered_image"] == path
        assert "tip" in result
        os.remove(path)

    def test_invalid_png_stripped_and_file_deleted(self):
        from mathematica_mcp.server import _attach_image_if_valid

        fd, path = tempfile.mkstemp(suffix=".png")
        os.write(fd, b"NOT A PNG")
        os.close(fd)
        assert os.path.exists(path)

        result = {
            "is_graphics": True,
            "image_path": path,
            "output": "[Graphics rendered to image: ...]",
            "output_inputform": "Graphics[Circle[]]",
        }
        _attach_image_if_valid(result)

        assert "rendered_image" not in result
        assert "image_path" not in result
        assert result["output"] == "Graphics[Circle[]]"
        # The invalid file must be deleted from disk, not just hidden.
        assert not os.path.exists(path)

    def test_missing_file_stripped(self):
        from mathematica_mcp.server import _attach_image_if_valid

        result = {
            "is_graphics": True,
            "image_path": "/tmp/nonexistent_png_test.png",
            "output": "[Graphics rendered]",
            "output_inputform": "Graphics[...]",
        }
        _attach_image_if_valid(result)

        assert "rendered_image" not in result
        assert result["output"] == "Graphics[...]"


class TestImageFromResult:
    """Verify _image_from_result validates PNG before returning bytes."""

    async def test_valid_png_returns_image(self, tmp_path, tiny_png):
        from mathematica_mcp.server import _image_from_result

        path = tmp_path / "valid.png"
        png = tiny_png()
        path.write_bytes(png)
        img = await _image_from_result({"path": str(path)})
        assert img.data == png
        # File should be cleaned up after read
        assert not path.exists()

    async def test_invalid_png_raises_and_cleans_up(self, tmp_path, tiny_png):
        from mathematica_mcp.server import _image_from_result

        path = tmp_path / "invalid.png"
        path.write_bytes(tiny_png()[:12])  # PNG magic present, but IHDR is truncated
        with pytest.raises(ToolError, match="Invalid or corrupt PNG") as error:
            await _image_from_result({"path": str(path)})

        # Invalid file must be deleted
        assert not path.exists()
        assert str(path) not in str(error.value)

    async def test_missing_file_raises(self, tmp_path):
        from mathematica_mcp.server import _image_from_result

        path = tmp_path / "missing.png"
        with pytest.raises(ToolError, match="Could not read the PNG") as error:
            await _image_from_result({"path": str(path)})
        assert str(path) not in str(error.value)

    async def test_read_failure_raises_and_cleans_up(self, monkeypatch, tmp_path, tiny_png):
        from mathematica_mcp import server as srv

        path = tmp_path / "unreadable.png"
        path.write_bytes(tiny_png())

        def refuse_read(*_args):
            raise PermissionError(f"Cannot read {path}")

        monkeypatch.setattr(srv, "open", refuse_read, raising=False)
        with pytest.raises(ToolError, match="Could not read the PNG") as error:
            await srv._image_from_result({"path": str(path)})
        assert not path.exists()
        assert str(path) not in str(error.value)
