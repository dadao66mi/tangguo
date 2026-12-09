#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
顺丰速运 · 积分签到 + 任务（YYB 全自动 v4.0）
=====================================================================
完整链路

    YYB 取码（wx code）
        ↓
    appOnLogin → suuid
        ↓
    GET /wechat-act/weixin/activity/sfnewactivity?suuid=xxx&bizCode={...}
        ↓ 
    Set-Cookie: sessionId / _login_user_id_ / _login_mobile_
        ↓
    mcs-mimp 全功能（签到 + 任务 + 积分商城）

【变量】
  yyb_gpt = IP：ref号
  例：   http://68.17.0.1:8000#1
  多账号用 & 或换行分隔

【定时】
  cron 5 9 * * * 每天一次

【关键点】
  · code 有效期只有几分钟，取到必须立刻用（脚本是连续的，没问题）
  · sfnewactivity 的 bizCode 里的 path 决定跳到哪个页面，积分用 /up-member/newPoints
  · 这样拿到的 CK 有效期约 1~1.5 小时，足够跑完签到+任务
=====================================================================
"""
import os
import re
import sys
import json
import time
import random
import hashlib
import argparse
import requests

APP_ID = 'wxd4185d00bf7e08ac'
PUBLIC_ID = 'gh_f9d9fca26a50'
UCMP = 'https://ucmp.sf-express.com'
MIMP = 'https://mcs-mimp-web.sf-express.com'
UA = ('Mozilla/5.0 (iPhone; CPU iPhone OS 16_3 like Mac OS X) '
      'AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 '
      'MicroMessenger/8.0.76(0x18004c3a) NetType/4G Language/zh_CN')
REFERER = 'https://servicewechat.com/%s/754/page-frame.html' % APP_ID
YYB_BASE = (os.environ.get('YYB_BASE') or 'http://172.17.0.1:18000').rstrip('/')

# 积分页的 bizCode（决定 302 跳到 /up-member/newPoints）
BIZ_CODE = json.dumps({
    'path': '/up-member/newPoints',
    'linkCode': 'SFAC20230803190840424',
    'supportShare': 'YES',
    'subCategoryCode': '1',
    'from': 'mypoint',
    'categoryCode': '1',
}, separators=(',', ':'), ensure_ascii=False)

SKIP_KEYWORDS = ['寄一单', '寄件', '国际件', '设置', '收件偏好',
                 '实名', '绑定', '认证', '每月累计', '累计寄',
                 'AI小丰', '参与积分活动']
REWARD_WAIT = (1.2, 2.6)


def say(tag, msg):
    print('%s %s' % (tag, msg), flush=True)


# ------------------------------------------------------------ YYB
def deep_find_code(obj, depth=0):
    """在 YYB 返回结构里递归找微信 code

    常见结构：
      {"code":0,"msg":"success","data":{"result":{"code":"0a1rE..."}}}
      {"result":{"code":"0a1rE..."}}
      {"code":"0a1rE..."}
    注意区分业务码 code:0（数字）和微信 code（16位以上字符串）
    """
    if depth > 5 or obj is None:
        return None
    if isinstance(obj, str):
        return obj if len(obj) >= 16 else None
    if isinstance(obj, dict):
        # 优先看 result 节点
        for key in ('result', 'data', 'code'):
            v = obj.get(key)
            if isinstance(v, dict):
                r = deep_find_code(v, depth + 1)
                if r:
                    return r
            elif isinstance(v, str) and len(v) >= 16:
                return v
        # 再看 errMsg 判断是否成功
        for key in ('errMsg', 'errmsg'):
            if isinstance(obj.get(key), str):
                return None
        for v in obj.values():
            if isinstance(v, dict):
                r = deep_find_code(v, depth + 1)
                if r:
                    return r
    if isinstance(obj, list):
        for v in obj:
            r = deep_find_code(v, depth + 1)
            if r:
                return r
    return None


def yyb_code(ref, base=None):
    base = (base or YYB_BASE).rstrip('/')
    s = requests.Session()
    s.trust_env = False
    hdr = {'Content-Type': 'application/json'}
    tk = (os.environ.get('YYB_TOKEN') or '').strip()
    if tk:
        hdr['Authorization'] = tk
    body = {'ref': str(ref), 'app_id': APP_ID}

    last = ''
    for ep in ('/wxapp/getCode', '/wx/code'):
        try:
            r = s.post(base + ep, headers=hdr, json=body, timeout=40)
            if r.status_code == 502:
                last = ('HTTP 502（微信侧拒绝/YYB 熔断）——可能是 ref 已被微信限流，'
                        '换新 ref 或等几分钟重试')
                continue
            if r.status_code == 429:
                last = 'HTTP 429（YYB 熔断）——等 retry_after 后再试，本轮别再取码'
                continue
            if r.status_code != 200:
                last = 'HTTP %s' % r.status_code
                continue
            d = r.json()
            cand = deep_find_code(d)
            if cand:
                return cand, 'ok'
            # 结构不对，把关键信息打出来方便排查
            msg = d.get('msg') if isinstance(d, dict) else ''
            last = '未取到 code（msg=%s）：%s' % (msg, json.dumps(d, ensure_ascii=False)[:100])
        except Exception as e:
            last = '%s: %s' % (type(e).__name__, str(e)[:60])
    return None, last or '取码失败'


# ------------------------------------------------------------ 客户端
class SFAccount:
    def __init__(self, note=''):
        self.note = note
        self.tag = '[%s]' % (note or '账号')
        self.s = requests.Session()
        self.s.trust_env = False
        self.session_id = ''
        self.stats = {'sign': '', 'tasks': 0, 'task_pts': 0,
                      'pts_before': None, 'pts_after': None,
                      'gain': None, 'fatal': ''}

    # ---------- 1. code → suuid ----------
    def login_by_code(self, code):
        r = self.s.get(UCMP + '/wxaccess/weixin/appOnLogin',
                       params={'code': code, 'publicId': PUBLIC_ID},
                       headers={'Accept': 'application/json', 'user-agent': UA,
                                'referer': REFERER,
                                'content-type': 'application/json',
                                'appId': 'wxapp-valid-0328',
                                'wxapp-version': 'V17.85'},
                       timeout=25)
        try:
            d = r.json()
        except Exception:
            return False, '非 JSON: %s' % r.text[:100]
        su = d.get('sessionId')
        if not su:
            return False, str(d)[:150]
        self.suuid = su
        return True, su

    # ---------- 2. suuid → CK ----------
    def suuid_to_ck(self, suuid):
        """访问积分页入口，自动跳转拿 mcs-mimp 会话"""
        url = UCMP + '/wechat-act/weixin/activity/sfnewactivity'
        params = {
            'bizCode': BIZ_CODE,
            'regSource': 'mypoint',
            'citycode': '022',
            'cityname': '天津',
            'wxapp-version': 'V17.85',
            'suuid': suuid,
        }
        try:
            r = self.s.get(url, params=params,
                           headers={'user-agent': UA}, allow_redirects=True,
                           timeout=30)
        except Exception as e:
            return False, '跳转异常: %s' % str(e)[:80]

        ck = self.s.cookies.get_dict()
        sid = ck.get('sessionId') or ck.get('JSESSIONID')
        if not sid:
            return False, '未拿到 sessionId（最终URL: %s）' % r.url[:80]
        self.session_id = sid
        self.mobile = ck.get('_login_mobile_', '')
        self.user_id = ck.get('_login_user_id_', '')
        return True, sid

    # ---------- mcs-mimp 请求 ----------
    def mimp(self, path, body=None, timeout=20):
        ts = str(int(time.time() * 1000))
        sig = hashlib.md5(('token=wwesldfs29aniversaryvdld29&timestamp=%s'
                           '&sysCode=MCS-MIMP-CORE' % ts).encode()).hexdigest()
        # 实测最小头：多带 Origin/Referer 反而报"权限验证失败"
        headers = {
            'Content-Type': 'application/json',
            'sysCode': 'MCS-MIMP-CORE',
            'timestamp': ts,
            'signature': sig,
            'platform': 'MINI_PROGRAM',
            'channel': 'mypoint',
        }
        # 只带这两个，多带 _login_* 反而报"权限验证失败"
        cookies = {'sessionId': self.session_id, 'JSESSIONID': self.session_id}
        try:
            # 用独立 session，避免继承 ucmp 跳转带来的其他 cookie
            r = requests.post(MIMP + path, headers=headers,
                              data=json.dumps(body) if body is not None else '{}',
                              cookies=cookies, timeout=timeout)
            try:
                return r.json()
            except Exception:
                return {'_raw': r.text[:200]}
        except Exception as e:
            return {'_err': '%s: %s' % (type(e).__name__, str(e)[:80])}

    # ---------- 业务 ----------
    def user_info(self):
        """小程序渠道的 CK 没权限调 queryUserInfo，改用 queryMineInfo"""
        return self.mimp('/mcs-mimp/commonPost/~memberIntegral~userInfoService~queryMineInfo',
                         {'deviceId': '96054fe2-4fb0-900f'})

    def today_sign(self):
        return self.mimp('/mcs-mimp/commonPost/~memberNonactivity~integralSignV2Service~getTodaySign', {})

    def do_sign(self):
        return self.mimp('/mcs-mimp/commonPost/~memberNonactivity~integralSignV2Service~sign', {'tab': 2})

    def mall_sign(self):
        return self.mimp('/mcs-mimp/commonPost/~memberNonactivity~integralTaskSignPlusService~automaticSignFetchPackage', {})

    def tasks(self):
        seen, out = set(), []
        for ct in ('1', '2', '3', '4', '01', '02', '03', '04'):
            d = self.mimp('/mcs-mimp/commonPost/~memberNonactivity~integralTaskStrategyService~queryPointTaskAndSignFromES',
                          {'channelType': ct, 'deviceId': '96054fe2-4fb0-900f'})
            if not (d and d.get('success')):
                continue
            for t in (d.get('obj') or {}).get('taskTitleLevels') or []:
                tc = t.get('taskCode') or ''
                if tc and tc not in seen:
                    seen.add(tc)
                    out.append(t)
        return out

    def finish_task(self, code):
        return self.mimp('/mcs-mimp/commonRoutePost/memberEs/taskRecord/finishTask', {'taskCode': code})

    def fetch_reward(self, t):
        return self.mimp('/mcs-mimp/commonPost/~memberNonactivity~integralTaskStrategyService~fetchIntegral',
                         {'strategyId': t.get('strategyId'), 'taskId': t.get('taskId'),
                          'taskCode': t.get('taskCode')})

    # ---------- 主流程 ----------
    def run(self):
        st = self.stats
        tag = self.tag

        info = self.user_info()
        obj = (info or {}).get('obj') or {}
        if not obj:
            st['fatal'] = 'CK 无效：%s' % str(info)[:80]
            say(tag, '❌ ' + st['fatal'])
            return st
        pts = obj.get('totalPoint') or obj.get('point') or obj.get('availablePoints') or obj.get('availablePoint')
        st['pts_before'] = pts
        m = self.mobile or ''
        say(tag, '👤 %s | 积分 %s' % ((m[:3] + '****' + m[-4:]) if len(m) >= 7 else '账号', pts))

        # 签到
        ys = self.today_sign()
        o = (ys or {}).get('obj') or {}
        if o.get('signed') is True:
            st['sign'] = '已签'
            say(tag, '📅 今日已签到 | 累计 %s 天' % o.get('dayCount'))
        else:
            r = self.do_sign()
            if (r or {}).get('success'):
                st['sign'] = '成功'
                say(tag, '✅ 签到成功')
            else:
                st['sign'] = '失败'
                say(tag, '⚠️ 签到：%s' % str(r)[:60])
        time.sleep(1)

        # 任务
        tasks = self.tasks()
        if tasks:
            todo = [t for t in tasks if t.get('status') in (1, 2)
                    and not any(k in str(t.get('title')) for k in SKIP_KEYWORDS)]
            say(tag, '📋 任务 %d 个，可做 %d' % (len(tasks), len(todo)))
            for t in todo:
                title = str(t.get('title'))
                r = self.finish_task(t.get('taskCode'))
                if (r or {}).get('success') and r.get('obj') is not False:
                    time.sleep(random.uniform(*REWARD_WAIT))
                    rr = self.fetch_reward(t)
                    if (rr or {}).get('success'):
                        st['tasks'] += 1
                        st['task_pts'] += int(t.get('point') or 0)
                        say(tag, '  ✅ %s +%s' % (title, t.get('point')))
                    else:
                        say(tag, '  ⚠️ %s 领奖失败' % title)
                else:
                    say(tag, '  ⏭ %s 跳过' % title)
                time.sleep(1)
        else:
            say(tag, '📋 任务列表为空')

        time.sleep(1)
        info2 = self.user_info()
        o2 = (info2 or {}).get('obj') or {}
        st['pts_after'] = (o2.get('totalPoint') or o2.get('point')
                           or o2.get('availablePoints') or o2.get('availablePoint'))
        if st['pts_before'] is not None and st['pts_after'] is not None:
            st['gain'] = st['pts_after'] - st['pts_before']
        say(tag, '💰 积分 %s → %s（%s）'
            % (st['pts_before'], st['pts_after'],
               ('+%d' % st['gain']) if st['gain'] is not None else '?'))
        return st


# ------------------------------------------------------------ 推送
def push(lines):
    if (os.environ.get('SF_PUSH') or os.environ.get('SFSY_PUSH') or '1') == '0':
        return
    txt = '\n'.join(lines)
    try:
        base = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, base)
        import sendNotify
        sendNotify.sendNotify('顺丰签到', txt)
        return
    except Exception:
        pass
    key = (os.environ.get('QYWX_KEY') or '').strip()
    if key:
        try:
            requests.post('https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=%s' % key,
                          json={'msgtype': 'text', 'text': {'content': txt}}, timeout=10)
        except Exception:
            pass


# ------------------------------------------------------------ main
def parse_accounts(raw):
    """解析 yyb_gpt，每段返回 (备注, ref, yyb_base)

    支持的写法：
      糖果块儿#3                                 → 用默认地址
      糖果块儿#http://172.17.0.1:18000#3          → 指定地址
      糖果块儿#http://172.17.0.1:18000#3#备注2     → 不推荐
      http://172.17.0.1:18000#2                   → 无备注，指定地址
      3                                            → 无备注，默认地址
    """
    out = []
    for seg in re.split(r'[&\n]', raw or ''):
        seg = seg.strip()
        if not seg:
            continue
        parts = [x.strip() for x in seg.split('#')]
        parts = [x for x in parts if x]
        if not parts:
            continue

        base = YYB_BASE
        ref = ''
        note = ''

        # 先摘出 URL 段
        rest = []
        for x in parts:
            if '://' in x:
                base = x.rstrip('/')
            else:
                rest.append(x)

        if not rest:
            # 只有 URL，没有 ref
            out.append(('', '', base))
            continue

        # rest 最后一段当 ref（纯数字）
        # 前面若有非数字的，当备注
        if re.fullmatch(r'\d+', rest[-1]):
            ref = rest[-1]
            if len(rest) >= 2:
                note = rest[0]
        else:
            # 没有纯数字 ref，第一段当备注、最后一段当 ref
            note = rest[0]
            ref = rest[-1]

        out.append((note, ref, base))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', help='直接用 code 调试')
    ap.add_argument('--suuid', help='直接用 suuid 调试（跳过取码）')
    args = ap.parse_args()

    raw = (os.environ.get('yyb_gpt') or os.environ.get('YYB_GPT')
           or os.environ.get('sf_gpt') or '').strip()
    accounts = parse_accounts(raw)

    print('=' * 56)
    print('🚚 顺丰速运 · 签到+任务（YYB 全自动 v4.0）')
    print('账号数：%d | YYB：%s' % (len(accounts), YYB_BASE))
    print('=' * 56)
    if not accounts and not (args.code or args.suuid):
        print('❌ 未配置变量 yyb_gpt')
        print('   格式：备注#ref号')
        return

    rows = []
    for i, (note, ref, base) in enumerate(accounts or [('调试', '', YYB_BASE)], 1):
        cli = SFAccount(note)
        tag = cli.tag

        # 1) 拿 suuid
        suuid = args.suuid
        if not suuid:
            code = args.code
            if not code:
                say(tag, '🎫 向 YYB 取码（%s  ref=%s）…' % (base, ref))
                code, msg = yyb_code(ref, base)
                if not code:
                    say(tag, '❌ 取码失败：%s' % msg)
                    rows.append((note, {'fatal': '取码失败'}))
                    continue
                say(tag, '🎫 取码 %s…' % code[:10])
            ok, suuid = cli.login_by_code(code)
            if not ok:
                say(tag, '❌ appOnLogin 失败：%s' % suuid)
                rows.append((note, {'fatal': '登录失败'}))
                continue
            say(tag, '🔑 suuid %s…' % suuid[:10])

        # 2) suuid → CK
        ok, res = cli.suuid_to_ck(suuid)
        if not ok:
            say(tag, '❌ 换 CK 失败：%s' % res)
            rows.append((note, {'fatal': '换CK失败'}))
            continue
        say(tag, '🍪 CK %s…' % res[:10])

        # 3) 跑业务
        st = cli.run()
        rows.append((note, st))
        if i < len(accounts):
            time.sleep(random.uniform(3, 6))

    print()
    print('=' * 56)
    lines = ['🚚 顺丰签到+任务', time.strftime('%Y-%m-%d')]
    total = 0
    for note, st in rows:
        if st.get('fatal'):
            print('❌ %s：%s' % (note, st['fatal']))
            lines.append('❌ %s：%s' % (note, st['fatal']))
            continue
        g = st.get('gain') or 0
        total += g
        t = '✅ %s: %s | 任务%s个(+%s) | 积分+%s（%s→%s）' % (
            note, st.get('sign'), st.get('tasks', 0), st.get('task_pts', 0), g,
            st.get('pts_before'), st.get('pts_after'))
        print(t)
        lines.append(t)
    lines.append('—' * 20)
    lines.append('合计 +%s 积分' % total)
    print(lines[-1])
    push(lines)


if __name__ == '__main__':
    main()
