from urllib.parse import parse_qsl, urlsplit

from .encoding import decode
from .errors import RequestError


PREFIX = "/afterring/v1/"
STREAM_ACTIONS = {"verify_stream"}


def target(raw):
    try:
        parsed = urlsplit(raw)
        pairs = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=12)
        params = dict(pairs)
        if len(params) != len(pairs):
            raise ValueError("参数重复")
        for name in ("start", "end", "expected_seq"):
            if name in params:
                params[name] = int(params[name])
        return parsed.path, params
    except ValueError as error:
        raise RequestError(400, "invalid_query", "查询参数无效") from error


def body(headers, stream):
    try:
        if headers.get_content_type() != "application/json":
            raise RequestError(415, "json_required", "请求须使用 JSON")
        length = int(headers.get("Content-Length", "0"))
        if not 0 < length <= 512 * 1024:
            raise RequestError(413, "body_limit", "请求体大小超界")
        data = stream.read(length)
        if len(data) != length:
            raise ValueError("请求体未读完")
        result = decode(data)
        if not isinstance(result, dict):
            raise ValueError("应为对象")
        return result
    except (UnicodeError, ValueError, RecursionError) as error:
        raise RequestError(400, "invalid_json", "无法解析 JSON 请求") from error


def raw_body(headers, stream, limit):
    """读取流式证据等二进制请求体，不做任何 JSON 解析。"""
    try:
        length = int(headers.get("Content-Length", "0"))
        if not 0 < length <= limit:
            raise RequestError(413, "body_limit", "请求体大小超界")
        data = stream.read(length)
        if len(data) != length:
            raise ValueError("请求体未读完")
        return data
    except ValueError as error:
        raise RequestError(400, "invalid_body", "无法读取二进制请求") from error
