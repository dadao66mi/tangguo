#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
================================================================================
              海尔智家APP (Haier) V2.0
================================================================================

【变量】
    hr_gpt = 备注#accessToken#userId
       都从抓包请求头里取：
       也兼容：备注#accessToken（userId 用内置默认值 1183850850）
       多账号：& 或换行分隔

【自动续期（按需，不是每次都刷）】
   hr_gpt = 备注#accessToken#userId#refreshToken
    第 4 段填 refreshToken 后启用：
     https://zj.haier.net/api-gw/oauthserver/account/v1/refreshToken
     抓不到refreshToken抓登录即可

    刷新时机（三选一触发，其余时候完全不碰 token）：
      ① 本地缓存 .haier_token_cache.json 里的有效期已过（默认 6 天）
      ② 签到报「用户信息获取失败」等失效错误 → 刷新后重试一次
      ③ 手动设 HR_FORCE_REFRESH=1

    刷新后：
      · 新 accessToken/refreshToken 写入本地缓存 .haier_token_cache.json（主）
        —— 下次运行时从这里读，不依赖环境变量是否更新
      · 同时把新值回写青龙变量 hr_gpt（可选，需配 OpenAPI）
        —— 目的是让变量本身也可读、可迁移；不配也能正常跑

    为什么不是每次刷新：
      海尔 refreshToken 刷新会让 App 上的旧 token 作废（App 掉线）。
      按需刷新 → 平均 6 天才掉一次，而非天天掉，也更不容易被风控。

    回写需要青龙 OpenAPI 凭据（系统设置 → 应用设置 → 新建应用）：
      QL_URL            http://127.0.0.1:5700
      QL_CLIENT_ID
      QL_CLIENT_SECRET
    不配则只在日志里打印，不影响签到（但变量不会自动更新）。

    相关开关：
      HR_REFRESH_DAYS     提前几天刷新，默认 6
      HR_FORCE_REFRESH=1  本次强制执行刷新
      HR_NO_REFRESH=1     本次完全跳过刷新
      HR_CACHE_FILE       自定义缓存文件路径

【说明】
    签到奖励：7 天一个周期，共 25 海贝
      第1天1 / 第2天3 / 第3天1 / 第4天2 / 第5天5 / 第6天3 / 第7天10

【定时】
    cron: 0 9 * * *

================================================================================
"""
import os
import re
import sys
import time
import json
import hashlib
import random

import requests

ENV_NAME = 'hr_gpt'
APP_ID = 'MB-UZHSH-0001'
DEFAULT_CLIENT_ID = 'ADB9BD55-6F77-4128-91F8-F571A81E5153'
APP_KEY = '5dfca8714eb26e3a776e58a8273c8752'

SIGN_URL = 'https://zj.haier.net/api-gw/zjBaseServer/daily/sign'
STATUS_URL = 'https://zj.haier.net/api-gw/zjBaseServer/daily/getSignStatus'
BEI_URL = 'https://hzy.haier.com/vipCode/integralCenter/getHaiBeiCount'

# ---- OAuth 刷新 token（自动续期，接口来自 banto6/haier 逆向）----
REFRESH_URL = 'https://zj.haier.net/api-gw/oauthserver/account/v1/refreshToken'

# 浏览任务
SVC_BASE = 'https://service.haiersmarthomes.com'
SVC_TASK_URL = SVC_BASE + '/entranceapi/growthRecord/saveTaskComplete'
SVC_PAGE = SVC_BASE + '/app/index.html'
HZY_TASK_LIST = 'https://hzy.haier.com/vipCode/taskCenter_fufei/getGrowthTaskList'
USER_ID_DEFAULT = '1183850850'
# cdpPlatform 成长任务网关（仓库版验证可用）
CDP_KAFKA = 'https://hzy.haier.com/vipCode/cdpPlatform/sendKafkaByMemberActive'
GRADE_URL = 'https://hzy.haier.com/vipCode/taskCenter_fufei/getGradeByGrowthValue'

# linkcook（冰箱 AI 食材管理）签名
LC_BASE = 'https://fridge.linkcook.cn'
LC_KEY = '123e1ad7a6bf77ef293f29debd7c0188'
LC_SYS = 'QD-HAIER-APP'
FAMILY_ID_DEFAULT = '736249854056000000'

UA = 'Uplus/10.20.0 (iPhone; iOS 16.3; Scale/3.00)'
NOTIFY_TITLE = '海尔智家签到 🌊'

_ACC = None


def log(*a):
    tag = '[%s] ' % _ACC['name'] if _ACC else ''
    print(tag + ' '.join(str(x) for x in a), flush=True)


def mask(s):
    s = str(s or '')
    return s[:8] + '****' + s[-4:] if len(s) > 16 else s


# ==================== 账号解析 ====================
def parse_entries():
    """备注#accessToken#userId  或  备注#accessToken"""
    raw = (os.environ.get(ENV_NAME) or '').strip()
    if not raw:
        return []
    out = []
    for line in re.split(r'[&\n]+', raw):
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split('#')]
        rt = ''
        if len(parts) >= 4:
            # 备注#accessToken#clientId#refreshToken
            name, tok, cid, rt = parts[0], parts[1], parts[2], parts[3]
        elif len(parts) == 3:
            # 老格式：备注#accessToken#userId（userId 是纯数字）
            name, tok, cid = parts[0], parts[1], parts[2]
        elif len(parts) == 2:
            name, tok, cid = parts[0], parts[1], DEFAULT_CLIENT_ID
        else:
            name, tok, cid = '账号%d' % (len(out) + 1), parts[0], DEFAULT_CLIENT_ID
        if not tok:
            continue
        # 第三段若是纯数字，当 userId 处理，clientId 用默认值
        if cid.isdigit():
            cid = DEFAULT_CLIENT_ID
        out.append({'name': name or '账号%d' % (len(out) + 1),
                    'token': tok, 'client_id': cid, 'refresh_token': rt})
    return out


# ==================== 青龙 OpenAPI（变量回写）====================
class Qinglong:
    """把续期换到的新 refreshToken 写回青龙变量，实现「变量侧永续」

    需要青龙环境变量：
        QL_URL            默认 http://127.0.0.1:5700
        QL_CLIENT_ID      青龙 系统设置 → 应用设置 里新建
        QL_CLIENT_SECRET
    不配则只打印，不回写（功能照常）。
    """

    def __init__(self):
        self.base = (os.environ.get('QL_URL') or 'http://127.0.0.1:5700').rstrip('/')
        self.cid = (os.environ.get('QL_CLIENT_ID') or '').strip()
        self.csec = (os.environ.get('QL_CLIENT_SECRET') or '').strip()
        self.name = (os.environ.get('HR_QL_CK_NAME') or ENV_NAME).strip()
        flag = (os.environ.get('HR_WRITE_QL') or '').strip().lower()
        self.enabled = bool(self.cid and self.csec) and flag not in ('0', 'false', 'no', 'off')
        self._token = None
        self._cache = None

    def _tok(self):
        if self._token:
            return self._token
        r = requests.get('%s/open/auth/token' % self.base,
                         params={'client_id': self.cid, 'client_secret': self.csec},
                         timeout=15)
        j = r.json()
        if j.get('code') != 200:
            raise RuntimeError('青龙取 token 失败: %s' % j)
        self._token = j['data']['token']
        return self._token

    def _h(self):
        return {'Authorization': 'Bearer %s' % self._tok(),
                'Content-Type': 'application/json'}

    def list_envs(self):
        if self._cache is not None:
            return self._cache
        r = requests.get('%s/open/envs' % self.base,
                         params={'searchValue': self.name}, headers=self._h(), timeout=15)
        self._cache = [e for e in (r.json().get('data') or []) if e.get('name') == self.name]
        return self._cache

    def set_env(self, value):
        envs = self.list_envs()
        if not envs:
            requests.post('%s/open/envs' % self.base,
                          json=[{'name': self.name, 'value': value, 'remarks': '海尔自动续期'}],
                          headers=self._h(), timeout=15)
            self._cache = None
            return '已新建变量 %s' % self.name
        e = envs[0]
        requests.put('%s/open/envs' % self.base,
                     json={'id': e['id'], 'name': self.name, 'value': value,
                           'remarks': e.get('remarks') or '海尔自动续期'},
                     headers=self._h(), timeout=15)
        self._cache = None
        return '已更新变量 %s' % self.name


_QL = Qinglong()


def save_back_to_ql(accounts):
    """把所有账号当前的 refreshToken 写回 hr_gpt（格式：备注#token#clientId#refresh）"""
    if not _QL.enabled:
        return
    lines = []
    for a in accounts:
        rt = a.get('refresh_token')
        if rt:
            lines.append('%s#%s#%s#%s' % (a['name'], a['token'], a['client_id'], rt))
        else:
            lines.append('%s#%s#%s' % (a['name'], a['token'], a['client_id']))
    value = '&'.join(lines)
    try:
        msg = _QL.set_env(value)
        log('🔐 %s（新 refreshToken 已保存）' % msg)
    except Exception as e:
        log('⚠️ 回写青龙失败：%s' % str(e)[:80])


# ==================== 本地缓存（避免频繁刷新）====================
import pathlib

CACHE_FILE = pathlib.Path(os.environ.get('HR_CACHE_FILE')
                          or (pathlib.Path(__file__).resolve().parent / '.haier_token_cache.json'))


def load_cache():
    try:
        if CACHE_FILE.exists():
            return json.loads(CACHE_FILE.read_text(encoding='utf-8'))
    except Exception:
        pass
    return {}


def save_cache(d):
    try:
        CACHE_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding='utf-8')
    except Exception as e:
        log('   ⚠️ 写缓存失败：%s' % str(e)[:60])


def cache_key(acc):
    return acc.get('client_id') or acc.get('name') or 'default'


def needs_refresh(acc):
    """判断是否需要刷新：
       - 没配 refreshToken → 不需要（也没法刷）
       - 缓存里有「最近验证有效」的日期，且距今 < HR_REFRESH_DAYS（默认 6 天）→ 不刷
       - 否则刷新
    """
    if not acc.get('refresh_token'):
        return False
    days = int(os.environ.get('HR_REFRESH_DAYS') or '6')
    c = load_cache()
    rec = c.get(cache_key(acc)) or {}
    last = rec.get('valid_until') or 0
    now = int(time.time())
    if last > now:
        left = (last - now) / 86400
        log('   ⏳ 缓存显示 token 还有 %.1f 天有效期，跳过刷新' % left)
        return False
    return True


def mark_valid(acc, seconds=863999):
    """把当前 token 存进缓存，并记录下次该刷新的时间（默认 6 天后）"""
    days = int(os.environ.get('HR_REFRESH_DAYS') or '6')
    c = load_cache()
    c[cache_key(acc)] = {
        'token': acc.get('token') or '',
        'refresh_token': acc.get('refresh_token') or '',
        'valid_until': int(time.time()) + min(seconds, days * 86400),
        'updated': time.strftime('%Y-%m-%d %H:%M:%S'),
        'client_id': acc.get('client_id'),
    }
    save_cache(c)


def load_cached_token(acc):
    """从缓存恢复 token（缓存比变量新时优先用缓存）"""
    rec = (load_cache().get(cache_key(acc)) or {})
    if rec.get('token') and rec.get('valid_until', 0) > int(time.time()):
        return rec.get('token'), rec.get('refresh_token') or acc.get('refresh_token')
    return None, None


# ==================== OAuth 刷新（自动续期）====================
def _sign(app_id, app_key, timestamp, body, url):
    """海尔网关签名：SHA256(path + body去空白 + appId + appKey + timestamp)"""
    from urllib.parse import urlparse
    path = urlparse(url).path
    b = str(body).replace('\t', '').replace('\r', '').replace('\n', '').replace(' ', '')
    return hashlib.sha256((path + b + str(app_id) + str(app_key) + str(timestamp)).encode()).hexdigest()


def refresh_token(acc):
    """用 refreshToken 换新 token，返回 (new_token, new_refresh) 或 None"""
    rt = acc.get('refresh_token')
    if not rt:
        return None
    body = json.dumps({'refreshToken': rt}, ensure_ascii=False, separators=(',', ':'))
    ts = str(int(time.time() * 1000))
    seq = time.strftime('%Y%m%d%H%M%S') + str(random.randint(100000, 999999))
    h = {
        'accessToken': acc['token'],
        'appId': APP_ID,
        'appKey': APP_KEY,
        'clientId': acc['client_id'],
        'sequenceId': seq,
        'sign': _sign(APP_ID, APP_KEY, ts, body, REFRESH_URL),
        'timestamp': ts,
        'timezone': '+8',
        'language': 'zh-CN',
        'Content-Type': 'application/json;charset=utf-8',
        'User-Agent': UA,
    }
    try:
        r = requests.post(REFRESH_URL, headers=h, data=body.encode('utf-8'), timeout=20)
        j = r.json()
        if str(j.get('retCode')) != '00000':
            log('   ⚠️ 刷新失败：%s' % (j.get('retInfo') or j.get('retCode')))
            return None
        info = ((j.get('data') or {}).get('tokenInfo')) or {}
        at = info.get('accountToken')
        if not at:
            log('   ⚠️ 刷新响应缺 accountToken')
            return None
        log('   🔄 token 已刷新（expiresIn=%s）' % info.get('expiresIn'))
        return at, (info.get('refreshToken') or rt)
    except Exception as e:
        log('   ⚠️ 刷新异常：%s' % str(e)[:80])
        return None


# ==================== HTTP ====================
def headers(acc, with_web=False):
    h = {
        'accountToken': acc['token'],
        'accessToken': acc['token'],
        'appId': APP_ID,
        'clientId': acc['client_id'],
        'Content-Type': 'application/json',
        'Accept': '*/*',
        'User-Agent': UA,
        'Accept-Language': 'zh-Hans-CN;q=1',
        'sourceClient': '1',
        'grayMode': 'false',
        'timestamp': str(int(time.time() * 1000)),
        'appVersion': '10.20.0',
    }
    if with_web:
        h.update({'appKey': APP_KEY,
                  'Origin': 'https://zjrs.haier.net',
                  'Referer': 'https://zjrs.haier.net/'})
    return h


def get_sign_status(acc):
    try:
        r = requests.get(STATUS_URL, headers=headers(acc, with_web=True), timeout=20)
        j = r.json()
        if str(j.get('retCode')) == '00000':
            return j.get('data') or {}
        log('   ⚠️ 查询状态失败：%s' % (j.get('retInfo') or j.get('retCode')))
    except Exception as e:
        log('   ⚠️ 查询异常：%s' % str(e)[:80])
    return None


def do_sign(acc):
    try:
        r = requests.post(SIGN_URL, headers=headers(acc), data=b'{}', timeout=20)
        return r.json()
    except Exception as e:
        return {'retCode': '-999', 'retInfo': str(e)[:100]}


def get_beicount(acc):
    try:
        url = '%s?vipCode_domainName=Haier&vipCode_ssotoken=%s' % (BEI_URL, acc['token'])
        r = requests.post(url, headers={'Content-Type': 'application/x-www-form-urlencoded'},
                          timeout=20)
        j = r.json()
        if j.get('isSuccess'):
            return j.get('data')
    except Exception:
        pass
    return None


# ==================== 浏览任务 ====================
def svc_headers(acc):
    """居家服务板块任务接口的专用头"""
    return {
        'Content-Type': 'application/json',
        'Accept': '*/*',
        'Accept-Language': 'zh-Hans-CN;q=1',
        'User-Agent': UA,
        'token': acc['token'],
        'x-service-token': acc['token'],
    }


def cdp_headers():
    return {
        'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
        'Origin': 'null',
        'Accept': 'application/json, text/plain, */*',
        'User-Agent': UA,
        'Connection': 'keep-alive',
        'Accept-Language': 'zh-CN,zh-Hans;q=0.9',
    }


def cdp_base(acc):
    uid = acc.get('user_id') or USER_ID_DEFAULT
    return {'channel': 'ZJ', 'brandName': 'zjst',
            'vipCode_userId': uid,
            'vipCode_domainName': 'Haier',
            'vipCode_ssotoken': acc['token']}


def do_visit_task_center(acc):
    """每日来访任务中心：cdpPlatform 推送 eventId=MB10731"""
    try:
        p = cdp_base(acc)
        p.update({'eventId': 'MB10731', 'type': '1'})
        r = requests.post(CDP_KAFKA, headers=cdp_headers(), data=p, timeout=20)
        return bool(r.json().get('isSuccess'))
    except Exception:
        return False


def do_growth_sign(acc):
    """成长中心每日签到：eventId=MB10732"""
    try:
        p = cdp_base(acc)
        p.update({'eventId': 'MB10732', 'type': '1'})
        r = requests.post(CDP_KAFKA, headers=cdp_headers(), data=p, timeout=20)
        return bool(r.json().get('isSuccess'))
    except Exception:
        return False


def get_grade(acc):
    """查成长等级"""
    try:
        p = {'brandName': 'zjst',
             'vipCode_userId': acc.get('user_id') or USER_ID_DEFAULT,
             'vipCode_domainName': 'Haier',
             'vipCode_ssotoken': acc['token']}
        r = requests.post(GRADE_URL, headers=cdp_headers(), data=p, timeout=20)
        j = r.json()
        if j.get('isSuccess'):
            return j.get('result'), j.get('growthValue')
    except Exception:
        pass
    return None, None


def lc_headers(acc, path, ts=None):
    """linkcook 接口签名头
       sign = MD5(path + systemId + 密钥 + timestamp + timestamp)
    """
    ts = str(ts or int(time.time() * 1000))
    sign = hashlib.md5((path + LC_SYS + LC_KEY + ts + ts).encode()).hexdigest()
    uid = acc.get('user_id') or USER_ID_DEFAULT
    fam = acc.get('family_id') or FAMILY_ID_DEFAULT
    dev = 'USERID' + uid
    return {
        'Content-Type': 'application/json;charset=utf8',
        'User-Agent': UA,
        'Accept': '*/*',
        'access_token': acc['token'],
        'client_id': acc['client_id'],
        'system_id': LC_SYS, 'systemId': LC_SYS,
        'timestamp': ts,
        'sequence_id': ts, 'sequenceId': ts,
        'device_id': dev, 'deviceId': dev,
        'login_user_id': uid, 'bind_user_id': uid,
        'operaterUcUserId': uid, 'operaterAppUserId': uid,
        'u_home_id': uid,
        'family_id': fam, 'familyId': fam,
        'type_id': 'BCD-GENERAL-FRIDGE', 'typeId': 'BCD-GENERAL-FRIDGE',
        'model': 'BCD-GENERAL-FRIDGE',
        'storage_source': 'MOBILE',
        'sign': sign,
    }


def do_ai_food_task(acc):
    """逛一逛 AI 饮食智能体"""
    path = '/storage/ai/agent/growth/task/record'
    uid = acc.get('user_id') or USER_ID_DEFAULT
    body = {'brandName': 'zjst', 'userId': uid, 'taskTypeCode': 'TASK7734'}
    try:
        r = requests.post(LC_BASE + path, headers=lc_headers(acc, path),
                          data=json.dumps(body).encode(), timeout=20)
        j = r.json()
        d = j.get('data') or {}
        if d.get('success') is True:
            return True, '成功'
        msg = d.get('message') or j.get('msg') or ''
        if '次数限制' in str(msg):
            return True, '今日已完成'
        return False, msg[:40]
    except Exception as e:
        return False, str(e)[:60]


def do_svc_browse(acc):
    """浏览居家服务板块：先访问页面，再提交任务码 TASK1076"""
    try:
        requests.get(SVC_PAGE, headers={'User-Agent': UA}, timeout=15)
    except Exception:
        pass
    time.sleep(0.5)
    try:
        r = requests.post(SVC_TASK_URL, headers=svc_headers(acc),
                          data=json.dumps({'taskTypeCode': 'TASK1076'}).encode(), timeout=20)
        j = r.json()
        st = str(j.get('status'))
        msg = j.get('data') or j.get('msg') or ''
        if st == '200':
            return True, msg
        if '次数限制' in str(msg):
            return True, '今日已完成'
        return False, msg
    except Exception as e:
        return False, str(e)[:60]


# ==================== 单账号 ====================
def run_account(acc, _retried=False):
    out = {'name': acc['name'], 'ok': False, 'already': False,
           'days': 0, 'gain': 0, 'beicount': None, 'error': None, 'tasks': 0, 'grade': None, 'growth': None}

    log('👤 账号：%s' % acc['name'])
    log('   Token：%s ｜ clientId：%s' % (mask(acc['token']), mask(acc['client_id'])))

    # 0. 按需续期：缓存显示还有效就不刷，避免天天刷导致风控 / App 掉线
    #    HR_NO_REFRESH=1 强制不刷；HR_REFRESH_DAYS 控制提前几天刷（默认 6）
    force = os.environ.get('HR_NO_REFRESH') != '1' and os.environ.get('HR_FORCE_REFRESH') == '1'
    # 先用缓存里更新的 token（如果比变量里的新）
    ct, crt = load_cached_token(acc)
    if ct and ct != acc.get('token'):
        acc['token'] = ct
        acc['refresh_token'] = crt or acc.get('refresh_token')
        log('   📦 使用缓存中的 token（%s）' % mask(ct))

    if acc.get('refresh_token') and (force or needs_refresh(acc)):
        log('🔁 [0/3] 刷新 token')
        got = refresh_token(acc)
        if got:
            acc['token'], acc['refresh_token'] = got
            log('   新 Token：%s' % mask(acc['token']))
            _ACC['token'] = acc['token']
            _ACC['refresh_token'] = acc['refresh_token']
            save_back_to_ql([acc])
            mark_valid(acc)
    elif acc.get('refresh_token'):
        log('♻️ [0/3] 使用缓存的 token（未刷新，App 不受影响）')
    log('')

    # 1. 查状态
    log('🔐 [1/3] 查询签到状态')
    st = get_sign_status(acc)
    if st is None and acc.get('refresh_token'):
        # token 可能失效：再刷一次重试
        log('   🔄 查询失败，刷新 token 后重试')
        got = refresh_token(acc)
        if got:
            acc['token'], acc['refresh_token'] = got
            st = get_sign_status(acc)
    if st is None:
        # 状态查不到也可能能签，继续
        log('   ⚠️ 状态未知，仍尝试签到')
        st = {}
    else:
        out['days'] = st.get('totalSignDay') or 0
        if st.get('signStatus') is True:
            out['ok'] = True
            out['already'] = True
            log('   ℹ️ 今日已签到（累计 %s 天）' % out['days'])
            log('')
            # 不 return，继续做任务
            return run_tasks(acc, out)
        log('   ✅ 未签到，准备执行')
    log('')

    # 2. 签到
    log('📅 [2/3] 执行签到')
    j = do_sign(acc)
    code = str(j.get('retCode'))
    info = j.get('retInfo') or ''
    data = j.get('data') or {}

    if code == '00000':
        out['ok'] = True
        out['days'] = data.get('totalSignDay') or 0
        out['gain'] = data.get('haibeiCount') or 0
        log('   ✅ 签到成功 第 %s 天，+%s 海贝' % (data.get('signDay'), out['gain']))
    elif '已签' in info or '重复' in info:
        out['ok'] = True
        out['already'] = True
        log('   ℹ️ %s' % info)
    else:
        # token 失效类错误 → 刷新后重试一次
        need_rt = any(k in str(info) for k in
                      ('用户信息获取失败', '登录', 'token', '过期', '未授权', '401'))
        if need_rt and acc.get('refresh_token') and not _retried:
            log('   🔄 签到失败（%s），刷新 token 重试' % info[:30])
            got = refresh_token(acc)
            if got:
                acc['token'], acc['refresh_token'] = got
                _ACC['token'] = acc['token']
                _ACC['refresh_token'] = acc['refresh_token']
                save_back_to_ql([acc])
                mark_valid(acc)
                j2 = do_sign(acc)
                if str(j2.get('retCode')) == '00000':
                    d2 = j2.get('data') or {}
                    out['ok'] = True
                    out['days'] = d2.get('totalSignDay') or 0
                    out['gain'] = d2.get('haibeiCount') or 0
                    log('   ✅ 刷新后签到成功 第 %s 天，+%s 海贝'
                        % (d2.get('signDay'), out['gain']))
                    return run_tasks(acc, out)
                info = j2.get('retInfo') or info
        out['error'] = info or ('retCode=%s' % code)
        log('   ❌ 签到失败：%s' % out['error'])
        return out
    log('')

    return run_tasks(acc, out)


def run_tasks(acc, out):
    # 3. 浏览任务
    log('📋 [3/4] 浏览任务')
    tasks_ok = 0
    # 来访任务中心
    if do_visit_task_center(acc):
        tasks_ok += 1
        log('   ✅ 每日来访任务中心')
    else:
        log('   ⚠️ 每日来访任务中心 失败')
    time.sleep(1.2)

    # 成长中心签到（仓库版挖到的 MB10732）
    if do_growth_sign(acc):
        tasks_ok += 1
        log('   ✅ 成长中心每日签到')
    else:
        log('   ⚠️ 成长中心每日签到 失败')
    time.sleep(1.2)
    # 居家服务板块
    okb, msgb = do_svc_browse(acc)
    if okb:
        tasks_ok += 1
        log('   ✅ 浏览居家服务板块 %s' % ('（已完成）' if msgb == '今日已完成' else ''))
    else:
        log('   ⚠️ 浏览居家服务板块：%s' % msgb)
    time.sleep(1.0)
    # AI 饮食智能体
    oka, msga = do_ai_food_task(acc)
    if oka:
        tasks_ok += 1
        log('   ✅ 逛一逛AI饮食智能体 %s' % ('（已完成）' if msga == '今日已完成' else ''))
    else:
        log('   ⚠️ 逛一逛AI饮食智能体：%s' % msga)

    out['tasks'] = tasks_ok
    log('')

    # 4. 等级 + 余额
    log('💰 [4/5] 查询成长等级')
    grade, gv = get_grade(acc)
    out['grade'] = grade
    out['growth'] = gv
    log('   👑 %s ｜ 成长值 %s' % (grade or '-', gv or '-'))
    log('')

    log('💰 [5/5] 查询海贝')
    time.sleep(1.0)
    out['beicount'] = get_beicount(acc)
    log('   当前海贝：%s' % (out['beicount'],))
    return out


# ==================== 推送 ====================
def notify(title, content, timeout=15):
    key = os.environ.get('QYWX_KEY') or ''
    if not key:
        log('⚠️ 未配置 QYWX_KEY，跳过推送')
        return False
    body = {'msgtype': 'text',
            'text': {'content': '🔔 %s\n%s\n%s\n\n统计时间：%s' % (
                title, '-' * 20, content, time.strftime('%m-%d %H:%M:%S'))}}
    try:
        r = requests.post('https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=%s' % key,
                          data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                          headers={'Content-Type': 'application/json'}, timeout=timeout)
        j = r.json()
        if j.get('errcode') == 0:
            log('🚀 推送成功')
            return True
        log('❌ 推送失败：%s' % j.get('errmsg'))
    except Exception as e:
        log('💥 推送异常：%s' % e)
    return False


def build_report(results):
    if not results:
        return ''
    lines = ['【海尔智家 · 每日签到】']
    for r in results:
        if r.get('error'):
            lines.append('❌ %s：%s' % (r['name'], r['error']))
            continue
        lines.append('%s  ✅ %s' % (r['name'], '今日已签' if r.get('already') else '签到成功'))
        if r.get('gain'):
            lines.append('   🌊 +%d 海贝（连续第 %s 天）' % (r['gain'], r.get('days') or '-'))
        if r.get('days'):
            lines.append('   📅 累计签到 %s 天' % r['days'])
        if r.get('grade'):
            lines.append('   👑 %s（成长值 %s）' % (r['grade'], r.get('growth') or '-'))
        if r.get('tasks'):
            lines.append('   📋 完成任务：%d 个' % r['tasks'])
        if r.get('beicount') is not None:
            lines.append('   💰 海贝余额：%s' % r['beicount'])
    return '\n'.join(lines)


# ==================== 主流程 ====================
def main():
    global _ACC
    entries = parse_entries()
    if not entries:
        log('未设置或格式错误：%s = 备注#accessToken#userId' % ENV_NAME)
        return

    log('共 %d 个账号' % len(entries))
    results = []
    accs = []
    for i, e in enumerate(entries):
        acc = dict(e)
        accs.append(acc)
        _ACC = acc
        log('=' * 50)
        log('📱 账号 %d/%d' % (i + 1, len(entries)))
        log('=' * 50)
        try:
            results.append(run_account(acc))
        except Exception as ex:
            log('❌ 执行异常: %s' % ex)
            results.append({'name': acc['name'], 'error': str(ex)[:80]})
        if i < len(entries) - 1:
            time.sleep(3)

    # 把刷新得到的新 refreshToken 写回青龙变量，实现永续
    save_back_to_ql(accs)

    text = build_report(results)
    print('\n' + '=' * 50)
    print(text)
    print('=' * 50)
    notify(NOTIFY_TITLE, text)


if __name__ == '__main__':
    main()
