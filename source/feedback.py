"""Send user-entered feedback to a public form endpoint, without credentials."""
import json
import re
import urllib.error
import urllib.request

ENDPOINT = 'https://formspree.io/f/mrpqwbry'
MAX_CONTENT_CHARS = 8000
MAX_RESPONSE_BYTES = 64 * 1024


class FeedbackError(Exception):
    pass


def validate_endpoint(endpoint):
    if not re.fullmatch(r'https://formspree\.io/f/[A-Za-z0-9]{6,64}', str(endpoint)):
        raise FeedbackError('此版本尚未配置反馈服务，请联系发布者。')
    return endpoint


def compose(title, content, version, reply_email=''):
    title, content, reply_email = (str(value).strip() for value in (title, content, reply_email))
    if not title:
        raise FeedbackError('请填写反馈标题。')
    if len(title) > 80 or any(c in title for c in '\r\n'):
        raise FeedbackError('反馈标题请使用一行文字，不超过 80 字。')
    if not content:
        raise FeedbackError('请填写反馈内容，可包含操作步骤、遇到的问题或建议。')
    if len(content) > MAX_CONTENT_CHARS:
        raise FeedbackError('反馈内容请控制在 %s 字以内。' % MAX_CONTENT_CHARS)
    if reply_email and not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}", reply_email):
        raise FeedbackError('联系邮箱格式不正确；不需要回复时可以留空。')
    version = str(version).replace('\r', '').replace('\n', '')
    payload = {'subject': '[Wwise 响度管理器反馈] ' + title, 'message': content,
               'app_version': version}
    if reply_email:
        payload['email'] = reply_email
    return payload


def plain_text(payload):
    return '主题：%s\n程序版本：v%s\n联系邮箱：%s\n\n%s' % (
        payload['subject'], payload['app_version'], payload.get('email', '未填写'), payload['message'])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def submit(payload, endpoint=None, opener=None):
    """One POST only. An ambiguous timeout must never trigger an automatic retry."""
    endpoint = validate_endpoint(ENDPOINT if endpoint is None else endpoint)
    request = urllib.request.Request(endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'), method='POST',
        headers={'Content-Type': 'application/json; charset=utf-8', 'Accept': 'application/json',
                 'User-Agent': 'Wwise-Loudness-Feedback/1'})
    open_request = opener or urllib.request.build_opener(NoRedirect()).open
    try:
        with open_request(request, timeout=20) as response:
            status = response.status
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        messages = {400: '反馈服务未接受内容，请检查填写内容后重试。',
                    403: '反馈服务未开放程序提交，请联系发布者检查表单设置。',
                    404: '反馈服务暂时不可用，请稍后重试。',
                    422: '反馈服务未接受内容，请检查联系邮箱，或联系发布者检查表单设置。',
                    429: '提交过于频繁或反馈服务额度已用完，请稍后再试。'}
        raise FeedbackError(messages.get(exc.code, '反馈服务暂时不可用，内容已保留，请稍后重试。')) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise FeedbackError('网络中断或请求超时，提交结果未确认，内容已保留；请稍后重试。') from exc
    if len(raw) > MAX_RESPONSE_BYTES or not 200 <= status < 300:
        raise FeedbackError('反馈服务返回异常，提交结果未确认，内容已保留。')
    try:
        result = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeError) as exc:
        raise FeedbackError('反馈服务返回异常，提交结果未确认，内容已保留。') from exc
    if not isinstance(result, dict) or result.get('ok') is not True:
        raise FeedbackError('反馈未被接受，内容已保留；请联系发布者检查反馈服务。')
    return result
