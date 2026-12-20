import httpx
import pytest

from app.services import famileo_publish as fp


def test_create_post_returns_wall_id():
    captured = []

    def handler(request):
        assert request.url.path == "/api/families/777/posts"
        captured.append(request)
        return httpx.Response(200, json={"familyPost": {"wall_post_id": 9001}})

    with httpx.Client(transport=httpx.MockTransport(handler), base_url=fp.FAMILEO_BASE) as c:
        wall_id = fp.create_post(
            c, "777",
            text="Jolie journée",
            image_key="img/abc",
            published_at="2026-12-20T10:00:00",
        )

    assert wall_id == "9001"
    body = captured[0].content
    assert b'name="text"' in body
    assert b'name="image"' in body
    assert b'name="published_at"' in body
    assert b'name="is_private"' in body
    assert b"false" in body


def test_create_post_quota_raises_103():
    def handler(request):
        return httpx.Response(429, json={"code": 103, "msg": "quota"})

    with httpx.Client(transport=httpx.MockTransport(handler), base_url=fp.FAMILEO_BASE) as c:
        with pytest.raises(fp.FamileoError) as exc:
            fp.create_post(
                c, "777",
                text="x",
                image_key="img/abc",
                published_at="2026-12-20T10:00:00",
            )
    assert exc.value.code == 103
    assert "quota" in str(exc.value).lower()
