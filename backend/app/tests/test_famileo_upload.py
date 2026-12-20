import httpx
import pytest

from app.services import famileo_publish as fp


def test_upload_returns_key(tmp_path):
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0jpegbytes")
    s3_requests = []

    def handler(request):
        if request.url.path == "/api/v1/presigned_urls":
            return httpx.Response(200, json={
                "form": {
                    "attributes": {"action": "https://s3.example/up"},
                    "inputs": {"key": "img/abc", "policy": "p"},
                }
            })
        if request.url.host == "s3.example":
            s3_requests.append(request)
            return httpx.Response(204)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler), base_url=fp.FAMILEO_BASE) as c:
        key = fp.upload_image(c, str(img))

    assert key == "img/abc"
    assert len(s3_requests) == 1
    body = s3_requests[0].content
    assert b'name="file"' in body
    assert b'name="key"' in body


def test_upload_incomplete_presign_raises(tmp_path):
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0jpegbytes")

    def handler(request):
        return httpx.Response(200, json={"oops": True})

    with httpx.Client(transport=httpx.MockTransport(handler), base_url=fp.FAMILEO_BASE) as c:
        with pytest.raises(fp.FamileoError):
            fp.upload_image(c, str(img))


def test_upload_non_json_presign_raises_famileo_error(tmp_path):
    # An expired session often returns a 200 HTML login page; .json() must not
    # crash the run with a raw ValueError.
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0jpegbytes")

    def handler(request):
        return httpx.Response(200, text="<html>login</html>")

    with httpx.Client(transport=httpx.MockTransport(handler), base_url=fp.FAMILEO_BASE) as c:
        with pytest.raises(fp.FamileoError):
            fp.upload_image(c, str(img))
