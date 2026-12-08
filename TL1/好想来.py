#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
================================================================================
好想来好想来零食乐园 · 签到  【自动续期版 v2.1】
解决「会话接口 24 小时失效、频繁抓包」的问题
================================================================================

【核心改进】
  只需存一条「入口 URL」，脚本每次运行自动换取全新会话，永久不用抓包。
  抓包域名bx-index. meta-huanxuan.com
  
原理：
    微信打开活动时用的是这条入口地址，只带 openId + unionId（永久不变）：
      https://p9156316293705-saas.bx-index.meta-huanxuan.com/xm/activity/place/
        9156316293705/54-96920-cveiysksxi/v1-hdzywcjt?platform=3&openId=xxx&unionid=xxx

【变量】
     hxl_gpt
     备注#URL
     例：
      糖果块儿#https://p9156316293705-saas.bx-index.meta-huanxuan.com/xm/activity/place/9156316293705/54-96920-cveiysksxi/v1-hdzywcjt?platform=3&openId=257……&unionid=oZo3O……
  多账号用 & 或换行分隔；URL 内部的 & 会自动保护

【可选环境变量】
  XL_HOST          手动指定活动域名（一般不用，脚本自动处理）
  XL_PLAN_ID       活动ID，每月轮换时改
  XL_ACTIVITY_KEYWORD  活动名关键字，默认「签到」
  XL_ENABLED       0/false/off 停用

【定时】
  0 9 * * *

================================================================================
"""
import os
import re
import sys
import time
import json
import random
import string
import hashlib
import urllib.parse

import requests

ENV_NAME = 'hxl_gpt'

# ============ 活动开关 ============
DEFAULT_PLAN_ID = os.environ.get('XL_PLAN_ID') or '64734114048'
ACTIVITY_KEYWORD = (os.environ.get('XL_ACTIVITY_KEYWORD') or '签到').strip()
ENABLED = (os.environ.get('XL_ENABLED') or '1').strip().lower() not in ('0', 'false', 'off', 'no')

TOKEN_SALT = 'J7h8&^Bgs5#bn*7hn%!=kh308*bv2!s^'
SIGN_SALT = 'uh3$Hg&^HK876%gbxVG7f$%p=0M~>s1x'

UA = ('Mozilla/5.0 (iPhone; CPU iPhone OS 16_3 like Mac OS X) AppleWebKit/605.1.15 '
      '(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.76(0x18004c3a) '
      'NetType/4G Language/zh_CN')

# 域名候选（自动探测）
HOST_CANDIDATES = [
    'https://p8913620478250ohpk-saas.bx-activity.meta-xuantan.com',
    'https://p8913620478250l077-saas.bx-activity.meta-xuantan.com',
]
HOST = (os.environ.get('XL_HOST') or '').strip() or HOST_CANDIDATES[0]

_ACC = None


def log(*a):
    tag = '[%s] ' % _ACC['name'] if _ACC else ''
    print(tag + ' '.join(str(x) for x in a), flush=True)


def mask(s):
    s = str(s or '')
    return s[:20] + '****' + s[-6:] if len(s) > 30 else s


# ==================== 会话自动续期（核心新增） ====================
def refresh_session(entry_url):
    """访问入口 URL，跟随 302，拿到全新会话
       返回 dict: {cookie, li, host, ok, err}
    """
    if not entry_url:
        return {'ok': False, 'err': '入口URL为空'}

    s = requests.Session()
    s.headers.update({'User-Agent': UA})
    try:
        r = s.get(entry_url, allow_redirects=True, timeout=25)
    except Exception as e:
        return {'ok': False, 'err': '访问入口失败: %s' % str(e)[:80]}

    final_url = r.url or ''
    if 'saas_marketing_signin' not in final_url:
        return {'ok': False, 'err': '入口跳转异常: %s' % final_url[:90]}

    q = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)

    # 新域名 = 最终地址的 host
    new_host = '%s://%s' % (urllib.parse.urlparse(final_url).scheme,
                            urllib.parse.urlparse(final_url).netloc)

    # 组装 Cookie 串（保留原始值，不再二次拆分）
    ck_parts = []
    ck_dict = {}
    for k in ['appKey', 'consumerId', 'loginTime', 'ls', 'openId', 'placeId', 'unionId', 'userId']:
        v = s.cookies.get(k)
        if v:
            # 原始值形如 hdzy_wcjt_libxpj=66600151751476，直接保留
            ck_parts.append('%s=%s' % (k, v))
            ck_dict[k] = v
    cookie = '; '.join(ck_parts)

    ls_raw = s.cookies.get('ls') or ''
    li = ls_raw.replace('-1', '').rsplit('=', 1)[-1]
    if not li:
        li = q.get('li', [''])[0]

    if not cookie or not li:
        return {'ok': False, 'err': '会话参数不完整（li 或 cookie 缺失）'}

    return {
        'ok': True, 'cookie': cookie, 'li': li, 'host': new_host,
        'page_url': final_url,
        'cookie_dict': ck_dict,
        'plan_id': q.get('activityPlanId', [''])[0],
    }


# ==================== 账号解析 ====================
def parse_entries():
    """只支持入口 URL 格式：备注#https://...
       多账号用 & 或换行分隔；URL 内部的 & 会被自动保护"""
    raw = (os.environ.get(ENV_NAME) or '').strip()
    if not raw:
        return []
    # 保护 URL 里的 & 不被当账号分隔符
    raw = re.sub(r'(https?://[^\s#&]+(?:&[^\s#&]+)*)',
                 lambda mm: mm.group(1).replace('&', '\x01'), raw)
    out = []
    for line in re.split(r'[&\n]+', raw):
        line = line.strip()
        if not line:
            continue
        line = line.replace('\x01', '&')
        parts = [x.strip() for x in line.split('#', 1)]
        if len(parts) >= 2:
            name, body = parts[0], parts[1]
        else:
            name, body = '账号%d' % (len(out) + 1), parts[0]
        if body.startswith('ENTRY='):
            body = body[len('ENTRY='):].strip()
        if not (body.startswith('http://') or body.startswith('https://')):
            print('[跳过] 账号「%s」的变量不是入口 URL，已忽略' % name)
            continue
        out.append({'name': name, 'mode': 'entry', 'entry': body,
                    'cookie': ''})
    return out


def cookie_get(cookie, key):
    for kv in cookie.split(';'):
        kv = kv.strip()
        if not kv or '=' not in kv:
            continue
        k, v = kv.split('=', 1)
        if k.strip() == key:
            v = v.strip()
            if '=' in v:
                v = v.split('=', 1)[1]
            return v
    return ''


# ==================== 签名 ====================
def gen_nonce(n=32):
    return ''.join(random.choices(string.ascii_letters + string.digits, k=n))


def xm_sign(params):
    items = sorted(params.items(), key=lambda x: x[0])
    buf = ''
    for k, v in items:
        buf += json.dumps(v, separators=(',', ':')) if isinstance(v, (dict, list)) else str(v)
    return hashlib.md5((buf + SIGN_SALT).encode('utf-8')).hexdigest()


def build_headers(acc, sign_params, xm_token='', json_body=False, function_id='0'):
    h = {
        'User-Agent': UA,
        'Accept': 'application/json',
        'Referer': acc.get('referer') or ('%s/' % HOST),
        'nonceStr': sign_params['nonceStr'],
        'xmTimestamp': str(sign_params['xmTimestamp']),
        'xmSign': xm_sign(sign_params),
        'functionId': str(function_id),
    }
    if xm_token:
        h['xmToken'] = xm_token
    if json_body:
        h['Content-Type'] = 'application/json'
    return h


# ==================== 接口 ====================
def api_get(acc, path, query=None, xm_token='', function_id='0'):
    q = dict(query or {})
    ts = int(time.time() * 1000)
    nonce = gen_nonce()
    sign_params = dict(q)
    sign_params['nonceStr'] = nonce
    sign_params['xmTimestamp'] = ts
    q['nonceStr'] = nonce
    q['xmTimestamp'] = ts
    url = '%s%s?%s' % (HOST, path, urllib.parse.urlencode(q))
    r = requests.get(url, headers=build_headers(acc, sign_params, xm_token, function_id=function_id),
                     cookies=acc.get('_cookies'), timeout=20)
    try:
        return r.json()
    except Exception:
        return {'code': 'PARSE_ERR', 'desc': r.text[:120]}


def api_post(acc, path, payload, xm_token='', function_id='0'):
    ts = int(time.time() * 1000)
    nonce = gen_nonce()
    body = json.dumps(payload, separators=(',', ':'), ensure_ascii=False)
    sign_params = dict(payload)
    sign_params['nonceStr'] = nonce
    sign_params['xmTimestamp'] = ts
    if xm_token:
        sign_params['xmToken'] = xm_token
    url = '%s%s?nonceStr=%s&xmTimestamp=%d' % (HOST, path, nonce, ts)
    r = requests.post(url, data=body.encode('utf-8'),
                      headers=build_headers(acc, sign_params, xm_token, json_body=True,
                                            function_id=function_id),
                      cookies=acc.get('_cookies'), timeout=20)
    try:
        return r.json()
    except Exception:
        return {'code': 'PARSE_ERR', 'desc': r.text[:120]}


def get_xm_token(acc):
    c = acc['cookie']
    ls = cookie_get(c, 'ls')
    li = ls.rsplit('-', 1)[0] if '-' in ls else ls
    ts = int(time.time() * 1000)
    nonce = gen_nonce()
    token_sign = hashlib.md5(('%s%s%s%s' % (li, nonce, ts, TOKEN_SALT)).encode('utf-8')).hexdigest()
    url = '%s/xm/token/getUserToken?timestamp=%d&nonceStr=%s&tokenSign=%s' % (HOST, ts, nonce, token_sign)
    try:
        h = build_headers(acc, {'nonceStr': nonce, 'xmTimestamp': ts})
        r = requests.get(url, headers=h, cookies=acc.get('_cookies'), timeout=20)
        j = r.json()
    except Exception as e:
        log('   ⚠️ 获取 xmToken 异常：%s' % str(e)[:60])
        return ''
    if str(j.get('code')) == '0' and isinstance(j.get('data'), str):
        return j['data']
    log('   ⚠️ 获取 xmToken 失败：%s' % (j.get('desc') or j.get('code')))
    return ''




# ==================== 业务 ====================
def get_config(acc, today):
    return api_get(acc, '/activity/function/getConfig')


def get_activity_config(acc):
    """活动配置 = getConfig（返回 activityTitle / playBeginTime / playEndTime）"""
    j = api_get(acc, '/activity/function/getConfig')
    if isinstance(j, dict):
        j['_plan_id'] = acc.get('plan_id') or DEFAULT_PLAN_ID
    return j


def prepare_page(acc):
    """模拟进入活动页（关键！）
    服务端要求：先调 handleTask 登记「已进入活动」，否则 sign/action 返回
    -1 页面已发生变化，请重新进入活动（误导性提示）。
    实测 2026-12-07：加这一步后签到从 -1 变为 code 0 成功。
    """
    try:
        r1 = api_post(acc, '/activity/function/task/handleTask', {})
        time.sleep(0.8)
        r2 = api_post(acc, '/behavior/log', {'behaviorId': 1011000})
        time.sleep(0.5)
        log('   🚪 进入活动页标记：%s / %s' % (r1.get('desc'), r2.get('desc')))
        return str(r1.get('code')) == '0'
    except Exception as e:
        log('   ⚠️ 进入活动页失败：%s' % str(e)[:60])
        return False


def do_sign(acc, today, xm_token=None, prepared=False):
    if not prepared:
        prepare_page(acc)
    if not xm_token:
        xm_token = get_xm_token(acc)
    payload = {'patchDate': today}
    return api_post(acc, '/sign/action', payload, xm_token=xm_token)


def extract_prizes(data):
    """从签到返回里提取奖品名称列表"""
    prizes = []
    if not isinstance(data, dict):
        return prizes

    def add(v):
        if v and isinstance(v, str) and v.strip() and v not in prizes:
            prizes.append(v.strip())

    # actionResult.actionAward.rewardList
    ar = data.get('actionResult') or {}
    award = ar.get('actionAward') or {}
    for rw in (award.get('rewardList') or []):
        if isinstance(rw, dict):
            add(rw.get('prizeName') or rw.get('name') or rw.get('prizeTitle'))

    # mcPrizeInfo（社群券之类）
    mc = data.get('mcPrizeInfo') or {}
    if isinstance(mc, dict):
        add(mc.get('prizeName') or mc.get('prizeTitle') or mc.get('name'))

    # 直接字段兜底
    for k in ('prizeName', 'awardName', 'rewardName', 'prizeTitle'):
        add(data.get(k))

    # rewards_list / rewardList
    for key in ('rewardList', 'rewards_list', 'awardList'):
        for rw in (data.get(key) or []):
            if isinstance(rw, dict):
                add(rw.get('prizeName') or rw.get('name') or rw.get('title'))

    return prizes


def parse_sign_result(j):
    code = str(j.get('code'))
    desc = j.get('desc') or ''
    if code == '0':
        d = j.get('data') or {}
        return True, d, ''
    if '已签' in desc or '重复' in desc or code in ('4000026',):
        return False, None, '今日已签到'
    return False, None, desc or code


def count_signed(acc, today):
    """返回 (已签天数, 今日是否已签, 错误)"""
    r = api_get(acc, '/sign/getConfig', {'curDate': today})
    if str(r.get('code')) != '0':
        return None, None, r.get('desc')
    d = r.get('data') or {}
    cnt = d.get('signedDays')
    if cnt is None:
        cnt = sum(1 for it in (d.get('dateInfoList') or []) if it.get('signStatus') in (1, 2))
    # 今日状态：signStatus=1 表示已签
    today_signed = None
    for it in (d.get('dateInfoList') or []):
        if it.get('curDate') == today:
            today_signed = (it.get('signStatus') == 1)
            break
    if today_signed is None and d.get('curSignStatus') is not None:
        today_signed = (d.get('curSignStatus') == 1)
    return cnt, today_signed, None


# ==================== 单账号 ====================
def run_account(acc):
    global HOST
    today = time.strftime('%Y-%m-%d')
    out = {'name': acc['name'], 'ok': False, 'already': False,
           'prizes': [], 'error': None, 'days': None}

    log('👤 账号：%s' % acc['name'])

    # ========== 自动续期 ==========
    if acc.get('mode') == 'entry':
        log('🔄 自动续期会话（访问入口）...')
        rs = refresh_session(acc['entry'])
        if not rs['ok']:
            out['error'] = '会话续期失败：%s' % rs['err']
            log('   ❌ %s' % out['error'])
            return out
        acc['cookie'] = rs['cookie']
        acc['referer'] = rs.get('page_url', '')
        acc['_cookies'] = rs.get('cookie_dict') or {}
        HOST = rs['host']
        log('   ✅ 新会话已签发')
        log('   🌐 域名：%s' % HOST.split('//')[1])
        log('   🔑 li：%s' % mask(rs['li']))
        if rs.get('plan_id'):
            acc['plan_id'] = rs['plan_id']
            log('   🆔 activityPlanId：%s' % rs['plan_id'])

    log('')

    # 1. 校验登录态
    log('🔐 [1/4] 校验登录态')
    cfg = get_config(acc, today)
    if str(cfg.get('code')) != '0':
        out['error'] = '会话异常：%s' % (cfg.get('desc') or cfg.get('code'))
        log('   ❌ %s' % out['error'])
        return out
    log('   ✅ 登录有效')
    log('')

    # 2. 活动信息
    log('📋 [2/4] 活动信息')
    ac = get_activity_config(acc)
    if str(ac.get('code')) != '0':
        out['error'] = '读取活动配置失败：%s' % (ac.get('desc') or ac.get('code'))
        log('   ❌ %s' % out['error'])
        return out

    d = ac.get('data') or {}
    title = d.get('activityTitle') or ''
    begin = str(d.get('playBeginTime') or '')[:10]
    end = str(d.get('playEndTime') or '')[:10]
    log('   🎯 %s' % (title or '-'))
    log('   📅 %s ~ %s' % (begin or '-', end or '-'))

    if ACTIVITY_KEYWORD and ACTIVITY_KEYWORD not in title:
        out['error'] = '活动名不符（期望含「%s」，实际「%s」）' % (ACTIVITY_KEYWORD, title)
        log('   ❌ %s' % out['error'])
        return out

    # 月份校验：活动名通常形如「12月签到」，与本机月份对不上就提示重抓
    try:
        m_act = re.search(r'(\d{1,2})\s*月', title)
        cur_month = int(time.strftime('%m'))
        cur_year = time.strftime('%Y')
        if m_act:
            act_month = int(m_act.group(1))
            if act_month != cur_month:
                log('   ⚠️  活动名「%s」与当前月份（%d月）不符' % (title, cur_month))
                log('   ⚠️  可能已换月，若签到报「页面已变化」，请重新抓入口 URL')
        # 活动已结束也提示
        if end and end < time.strftime('%Y-%m-%d'):
            log('   ⚠️  活动已于 %s 结束，需要重新抓入口 URL' % end)
    except Exception:
        pass

    log('')

    # 3. 签到前状态
    log('📊 [3/4] 签到前状态')
    cnt, today_signed, err = count_signed(acc, today)
    if err:
        log('   ⚠️ 统计失败：%s' % err)
    else:
        log('   当前周期已签 %s 天' % cnt)
        out['days'] = cnt

    # 今日已签 → 直接结束（服务端对重复签到返回误导性的 -1 页面已变化）
    if today_signed:
        out['already'] = True
        log('   ℹ️  今日已签到，跳过')
        log('')
        return out
    log('')

    # 4. 签到
    log('✍️  [4/4] 执行签到')
    sr = do_sign(acc, today)
    ok, data, msg = parse_sign_result(sr)
    if ok:
        out['ok'] = True
        prizes = extract_prizes(data)
        out['prizes'].extend(prizes)
        if prizes:
            log('   ✅ 签到成功  奖品：%s' % '、'.join(prizes))
        else:
            log('   ✅ 签到成功（未返回具体奖品名）')
            if isinstance(data, dict):
                log('   返回体：%s' % json.dumps(data, ensure_ascii=False)[:400])
    elif '页面已发生' in str(msg) or '页面已变化' in str(msg):
        # 服务端对重复签到返回 -1，再查一次状态确认
        cnt_x, signed_x, _ = count_signed(acc, today)
        if signed_x:
            out['already'] = True
            log('   ℹ️  今日已签到（服务端返回 -1，复查确认已签）')
            out['days'] = cnt_x
        else:
            out['error'] = '签到失败：%s' % msg
            log('   ❌ %s' % out['error'])
    elif msg == '今日已签到':
        out['already'] = True
        log('   ℹ️  今日已签到')
    else:
        out['error'] = '签到失败：%s' % msg
        log('   ❌ %s' % out['error'])

    # 签到后复查
    time.sleep(1.5)
    cnt2, _, _ = count_signed(acc, today)
    if cnt2 is not None:
        out['days'] = cnt2
        log('   签到后已签 %s 天' % cnt2)

    return out


# ==================== 推送 ====================
def notify(title, content, timeout=15):
    """推送：优先 QYWX_KEY 企业微信机器人；否则尝试青龙 notify.py"""
    key = (os.environ.get('QYWX_KEY') or '').strip()
    if key:
        body = {'msgtype': 'text',
                'text': {'content': '🔔 %s\n%s\n%s\n\n推送时间：%s' % (
                    title, '-' * 20, content, time.strftime('%m-%d %H:%M:%S'))}}
        try:
            r = requests.post(
                'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=%s' % key,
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

    # 兜底：青龙自带的 sendNotify.py
    try:
        import importlib.util
        for cand in ['./sendNotify.py', '/ql/data/scripts/sendNotify.py',
                     os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sendNotify.py')]:
            if os.path.exists(cand):
                spec = importlib.util.spec_from_file_location('sendNotify', cand)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                mod.sendNotify(title, content)
                log('🚀 推送成功（青龙 notify.py）')
                return True
    except Exception as e:
        log('⚠️ 青龙推送失败：%s' % str(e)[:80])

    log('⚠️ 未配置 QYWX_KEY，且未找到 sendNotify.py，跳过推送')
    return False


def build_report(results):
    lines = []
    for r in results:
        if r['ok']:
            st, word = '✅', '签到成功'
        elif r.get('already'):
            st, word = 'ℹ️', '今日已签'
        else:
            st, word = '❌', '签到失败'

        line = '%s %s  %s' % (st, r['name'], word)

        if r.get('days') is not None:
            line += '\n   周期累计：%d 天' % r['days']

        if r.get('prizes'):
            line += '\n   🎁 奖励：%s' % '、'.join(r['prizes'])
        elif r.get('ok'):
            line += '\n   🎁 奖励：已领取（详情见高德/微信卡包）'

        if r.get('error'):
            line += '\n   ⚠️ %s' % r['error']
        lines.append(line)

    head = '📅 %s' % time.strftime('%Y-%m-%d')
    return head + '\n\n' + '\n\n'.join(lines)


# ==================== 主流程 ====================
def main():
    if not ENABLED:
        print('⏸️  XL_ENABLED 已关闭，跳过')
        return

    accounts = parse_entries()
    if not accounts:
        print('❌ 未配置变量 %s' % ENV_NAME)
        print('   格式：备注#入口URL')
        print('   例  ：糖果块儿#https://p9156316293705-saas.bx-index.meta-huanxuan.com/xm/activity/place/...')
        return

    print('=' * 60)
    print('好想来签到 · 自动续期版 v2.0')
    print('账号数：%d' % len(accounts))
    print('=' * 60)

    results = []
    for acc in accounts:
        global _ACC
        _ACC = acc
        print('')
        try:
            results.append(run_account(acc))
        except Exception as e:
            print('   💥 异常：%s' % str(e)[:120])
            results.append({'name': acc['name'], 'ok': False, 'already': False,
                            'prizes': [], 'error': str(e)[:80], 'days': None})
        time.sleep(2)

    text = build_report(results)
    print('')
    print('=' * 60)
    print('执行汇总')
    print('=' * 60)
    print(text)
    print('=' * 60)

    notify('好想来签到', text)


if __name__ == '__main__':
    main()
