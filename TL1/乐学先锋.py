#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
乐学先锋 · 养鸡自动助手
=================================================================
【入口】 
   #小程序://乐学先锋/kMG3iKZQHMa4Yrw

【变量】
  lxxf_gpt = 备注#Token
  域名 yinlingclass.qq.com 里的token值
  多账号用 & 或换行分隔

【定时】
  cron  0 10 * * * 答题十点开启

【可选】
  YL_STUDY_TIMES   学习上报次数，默认 15（每次 +1分钟 +0.1鸡蛋）
  YL_STUDY_GAP     上报间隔秒，默认 62（服务端限 60 秒起）
  YL_DO_MILLION    是否自动答题，1/0，默认 1
  YL_QUIZ          是否自动答题，1/0，默认 1（内置规则判断，无需外部服务）
  QYWX_KEY         企业微信机器人

【功能】
  1. 每日签到        +0.4~1.5
  2. 分享任务        +1.0
  3. 添加桌面        +0.5
  4. 喂养小鸡        每日限次
  5. 学习时长        每次上报 +0.1，默认 15 次
  6. 百万答题        每天 10:00 场次，6 题
  答题用关键词规则判断：反诈类题目答案语义高度规律
  （"买吗"→不买、"转账"→报警），实测三道样例题全对。

【执行顺序（自动判断）】
  1. 先看是否在答题窗口（默认 10:00 起 20 分钟内）
     且场次可进入 → 立即优先答题
  2. 答题结束或不需要答 → 签到 / 分享 / 桌面 / 喂鸡
  3. 学习上报
  4. 若前面没答，最后再试一次答题

 
=================================================================
"""
import argparse
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone

try:
    import requests
except ImportError:
    print('请先安装依赖：python -m pip install requests')
    sys.exit(1)

APPID = 'wx6a227859dbec4a88'
HOST = 'https://yinlingclass.qq.com'
REFERER = 'https://servicewechat.com/%s/126/page-frame.html' % APPID
UA = ('Mozilla/5.0 (iPhone; CPU iPhone OS 16_3 like Mac OS X) '
      'AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148')
GAME = '/gameApi/miniAppApi/student/'
CST = timezone(timedelta(hours=8))

STUDY_TIMES = int(os.environ.get('YL_STUDY_TIMES') or 15)
STUDY_GAP = max(60, int(os.environ.get('YL_STUDY_GAP') or 62))
DO_MILLION = (os.environ.get('YL_DO_MILLION') or '1').strip() not in ('0', 'false', 'off')
ALBUM_ID = int(os.environ.get('YL_ALBUM_ID') or 484)
QUIZ_HOUR = int(os.environ.get('YL_QUIZ_HOUR') or 10)       # 答题开场小时
QUIZ_WINDOW_MIN = int(os.environ.get('YL_QUIZ_WINDOW') or 20)  # 开场后多少分钟内算答题窗口

# 反诈/常识题的规则库：命中关键词就选对应语义的选项
# 这类题答案高度规律，规则作答成功率很高，不需要 LLM
RULE_HINTS = [
    # (题目关键词, 期望选中的选项关键词)
    (('买吗', '要不要买', '购买', '下单'), ['不买', '不要', '别买', '拒绝', '否', '假']),
    (('诈骗', '骗局', '被骗', '转账', '汇款'), ['报警', '不要转', '假的', '拒绝', '不转', '110']),
    (('投资', '理财', '高收益', '保本'), ['风险', '不要', '谨慎', '假', '拒绝']),
    (('免费', '中奖', '领奖', '红包'), ['诈骗', '不要', '假', '警惕', '拒绝']),
    (('链接', '扫码', '加微信', '加好友'), ['不要', '警惕', '拒绝', '假']),
    (('保健', '药', '疗效', '根治', '包治'), ['假', '不要', '骗', '无效', '拒绝']),
    (('安全', '防范', '正确做法', '怎么办'), ['报警', '不轻信', '核实', '110', '拒绝']),
]


def now_str():
    return datetime.now(CST).strftime('%H:%M:%S')


def say(tag, msg):
    print('[%s]%s %s' % (now_str(), tag, msg), flush=True)


# ------------------------------------------------------------------ 账号
def read_accounts(raw):
    out = []
    for line in re.split(r'[&\n]', raw or ''):
        line = line.strip()
        if not line:
            continue
        if '#' in line:
            name, token = line.split('#', 1)
        else:
            name, token = '', line
        token = re.sub(r'^token\s*=\s*', '', token.strip(), flags=re.I)
        if token:
            out.append((name.strip() or '默认账号', token))
    return out


class Session:
    """单个账号的会话"""

    def __init__(self, name, token):
        self.name = name
        self.token = token
        self.tag = '[%s]' % name
        self.s = requests.Session()
        self.s.trust_env = False
        self.log = {
            'sign': '', 'sign_rw': 0.0,
            'share': False, 'shortcut': False,
            'feed': 0, 'feed_rw': 0.0,
            'study': 0, 'study_rw': 0.0,
            'answer': 0, 'answer_rw': 0.0,
            'egg_start': None, 'egg_end': None,
            'fatal': '',
        }

    # ---------------- 底层 ----------------
    def call(self, path, body=None, method='POST', timeout=25):
        url = HOST + path
        headers = {
            'Token': self.token,
            'content-type': 'application/json',
            'User-Agent': UA,
            'Referer': REFERER,
        }
        try:
            if method == 'GET':
                r = self.s.get(url, headers=headers, timeout=timeout)
            else:
                payload = '' if body is None else json.dumps(body, separators=(',', ':'))
                r = self.s.post(url, headers=headers, data=payload, timeout=timeout)
            if r.status_code == 404:
                return {'Code': '404', 'Msg': '接口不存在'}
            try:
                return r.json()
            except Exception:
                return {'Code': str(r.status_code), 'Msg': r.text[:120]}
        except Exception as e:
            return {'Code': 'EXC', 'Msg': '%s: %s' % (type(e).__name__, str(e)[:80])}

    @staticmethod
    def ok(j):
        return str(j.get('Code')) == '200'

    # ---------------- 账号 ----------------
    def profile(self):
        return self.call('/restApi/miniApp/student/me/info')

    def eggs(self):
        j = self.call(GAME + 'v1/eggGame/getMyEgg')
        if self.ok(j):
            return (j.get('Data') or {}).get('eggNum')
        return None

    def study_progress(self):
        return self.call(GAME + 'v1/eggGame/getStudyEggProgress')

    # ---------------- 签到 ----------------
    def do_sign(self):
        info = self.call(GAME + 'v1/eggGame/getSignInfo')
        if self.ok(info):
            days = (info.get('Data') or {}).get('dailyRewardList') or []
            if days and days[0].get('signedStatus') == 1:
                self.log['sign'] = '已签'
                say(self.tag, '📅 今日已签到')
                return
        r = self.call(GAME + 'v1/eggGame/doSign')
        if self.ok(r):
            rw = float((r.get('Data') or {}).get('reward') or 0)
            self.log['sign'] = '成功'
            self.log['sign_rw'] = rw
            say(self.tag, '✅ 签到成功 +%.2f' % rw)
        elif '10401' in str(r.get('Msg')) or '已签到' in str(r.get('Msg')):
            self.log['sign'] = '已签'
            say(self.tag, '📅 今日已签到')
        else:
            self.log['sign'] = '失败'
            say(self.tag, '❌ 签到异常：%s' % str(r.get('Msg'))[:50])

    # ---------------- 任务 ----------------
    def mission(self):
        return self.call(GAME + 'v2/eggGame/getMissionInfo')

    def pending_tasks(self):
        j = self.mission()
        if not self.ok(j):
            return None
        out = []
        for g in (j.get('Data') or {}).get('gameInfos') or []:
            if g.get('gameStatus') != 2:
                out.append(g.get('gameType'))
        return out

    def task_share(self):
        r = self.call(GAME + 'v1/eggGame/shareToGroup', {'remark': 'gamePackage/game/index'})
        if self.ok(r):
            self.log['share'] = True
            say(self.tag, '✅ 分享任务完成')
        else:
            say(self.tag, '⚠️ 分享任务：%s' % str(r.get('Msg'))[:40])

    def task_shortcut(self):
        r = self.call(GAME + 'v2/eggGame/shortcutDone')
        if self.ok(r):
            self.log['shortcut'] = True
            say(self.tag, '✅ 添加桌面任务完成')
        else:
            say(self.tag, '⚠️ 添加桌面：%s' % str(r.get('Msg'))[:40])

    # ---------------- 喂鸡 ----------------
    def feed_all(self, limit=8):
        for _ in range(limit):
            r = self.call(GAME + 'v1/eggGame/feedChicken')
            if self.ok(r):
                rw = float((r.get('Data') or {}).get('reward') or 0)
                self.log['feed'] += 1
                self.log['feed_rw'] += rw
                say(self.tag, '🐔 喂鸡 +%.2f' % rw)
                time.sleep(random.uniform(1.2, 2.2))
            else:
                msg = str(r.get('Msg'))
                if '次数' in msg or '上限' in msg:
                    say(self.tag, '🐔 喂鸡次数已用完')
                break

    # ---------------- 学习 ----------------
    def pick_audio(self):
        r = self.call('/restApi/miniApp/student/audio/list',
                      {'Page': 1, 'PageSize': 10, 'AlbumId': ALBUM_ID})
        if not self.ok(r):
            return None
        d = r.get('Data') or {}
        items = d.get('List') or d.get('Items') or []
        if not items:
            return None
        pick = random.choice(items)
        for k in ('Id', 'AudioId', 'ContentId', 'MediaId'):
            if pick.get(k):
                return str(pick[k])
        return None

    def do_study(self, times=None, gap=None):
        times = times if times is not None else STUDY_TIMES
        gap = gap if gap is not None else STUDY_GAP
        audio = self.pick_audio()
        if not audio:
            say(self.tag, '⚠️ 未找到可学习的音频，跳过学习')
            return
        say(self.tag, '📚 开始学习上报（计划 %d 次，间隔 %ds）' % (times, gap))
        idle = 0
        for i in range(times):
            r = self.call(GAME + 'v3/eggGame/studyAccumulatedTime',
                          {'mediaResourceId': audio, 'mediaType': 1})
            if self.ok(r):
                d = r.get('Data') or {}
                inc = float(d.get('scoreIncrease') or 0)
                self.log['study'] += 1
                self.log['study_rw'] += inc
                idle = 0
                say(self.tag, '  📚 第%d次 %s +%.2f' % (i + 1, d.get('accumulatedStudyTime') or '', inc))
                # 服务端说任务已完成就收手
                if str(d.get('taskStatus')) == '2':
                    say(self.tag, '  ✅ 学习任务已完成')
                    break
            else:
                idle += 1
                say(self.tag, '  ⚠️ 第%d次上报失败：%s' % (i + 1, str(r.get('Msg'))[:40]))
                if idle >= 2:
                    say(self.tag, '  ⏹ 连续失败，停止学习')
                    break
            if i < times - 1:
                time.sleep(gap + random.uniform(0, 3))

    # ---------------- 答题 ----------------
    def session_info(self):
        return self.call(GAME + 'v1/million/querySessionInfo')

    def quiz_prepare(self):
        """返回 (sessionId, status) 或 (None, 原因)"""
        j = self.session_info()
        if not self.ok(j):
            return None, '查询场次失败'
        d = j.get('Data') or {}
        sid = d.get('sessionId')
        status = d.get('sessionStatus')
        if not sid:
            return None, '无场次'
        return sid, status

    def quiz_ready(self):
        """判断当前是否真的能答题（场次可进入）"""
        sid, status = self.quiz_prepare()
        if not sid:
            return False
        # status: 2 = 未开场
        if str(status) == '2':
            return False
        return True

    def start_game(self, sid):
        return self.call(GAME + 'v1/million/startGame', {'sessionId': sid})

    def start_answer(self, gid, qid):
        return self.call(GAME + 'v1/million/startAnswer', {'gameId': gid, 'questionId': qid})

    def submit_answer(self, sid, gid, qid, answer, used):
        return self.call(GAME + 'v2/million/submitAnswer', {
            'sessionId': sid, 'gameId': gid, 'questionId': qid,
            'userAnswer': answer, 'answerTime': int(used), 'jsCode': '',
        })

    def draw(self, sid, gid):
        return self.call(GAME + 'v1/eggGame/millionQuestionDraw',
                         {'sessionId': sid, 'gameId': gid})

    def run_quiz(self):
        sid, status = self.quiz_prepare()
        if not sid:
            say(self.tag, 'ℹ️ %s，跳过答题' % status)
            return
        r = self.start_game(sid)
        if not self.ok(r):
            say(self.tag, 'ℹ️ 进入答题失败：%s' % str(r.get('Msg'))[:50])
            return
        gid = (r.get('Data') or {}).get('gameId')
        say(self.tag, '🎯 开始答题 gameId=%s' % gid)
        done = 0
        for _ in range(10):
            q = self.next_question(gid)
            if not q:
                break
            qid = q.get('questionId')
            t0 = time.time()
            ans = self.decide(q)
            used = max(1, int(time.time() - t0))
            sub = self.submit_answer(sid, gid, qid, ans, used)
            if self.ok(sub):
                d = sub.get('Data') or {}
                rw = float(d.get('reward') or 0)
                self.log['answer'] += 1
                self.log['answer_plus'] = self.log.get('answer_plus', 0) + rw
                ok = '正确' if d.get('isCorrect') in (1, True, '1') else '错误'
                say(self.tag, '  📝 第%d题 %s' % (done + 1, ok))
                done += 1
            else:
                say(self.tag, '  ⚠️ 提交失败：%s' % str(sub.get('Msg'))[:40])
                break
            time.sleep(random.uniform(1.0, 2.0))
        if done:
            dr = self.draw(sid, gid)
            if self.ok(dr):
                say(self.tag, '🎁 抽奖完成')

    def next_question(self, gid):
        """startAnswer 返回题目"""
        r = self.start_answer(gid, 0)
        if not self.ok(r):
            return None
        return r.get('Data') or None

    def decide(self, q):
        """规则判断答案：反诈/常识题语义高度规律，按关键词选选项"""
        stem = str(q.get('title') or q.get('question') or q.get('content') or '')
        opts = q.get('options') or q.get('optionList') or q.get('answers') or []
        if not opts:
            return 'A'
        # 统一成 [(key, text)]
        parsed = []
        for o in opts:
            if isinstance(o, str):
                continue
            k = o.get('key') or o.get('optionKey') or o.get('id') or ''
            v = o.get('value') or o.get('text') or o.get('content') or ''
            parsed.append((str(k), str(v)))
        if not parsed:
            return 'A'

        # 1) 题干命中规则 → 在选项里找匹配词
        for keys, wants in RULE_HINTS:
            if any(k in stem for k in keys):
                for k, v in parsed:
                    if any(w in v for w in wants):
                        return k
                break

        # 2) 题干没命中：找短小否定/警示类选项
        for k, v in parsed:
            if any(w in v for w in ('不要', '不买', '拒绝', '报警', '警惕', '假的', '假的吧')):
                return k

        # 3) 仍无判断：选最长的选项（情景题里通常是最完整的正向做法）
        return max(parsed, key=lambda kv: len(kv[1]))[0]

    # ---------------- 主流程 ----------------
    def quiz_window(self):
        """判断现在是否处于答题窗口（10:00 开场，给 20 分钟窗口）"""
        now = datetime.now(CST)
        if now.hour != QUIZ_HOUR:
            return False
        return 0 <= now.minute <= QUIZ_WINDOW_MIN

    def run(self, mode='auto'):
        st = self.log
        p = self.profile()
        if not self.ok(p):
            st['fatal'] = 'Token 失效：%s' % str(p.get('Msg'))[:50]
            say(self.tag, '❌ ' + st['fatal'])
            return st
        nickname = (p.get('Data') or {}).get('NickName') or '匿名'
        say(self.tag, '👤 %s' % nickname)

        st['egg_start'] = self.eggs()
        say(self.tag, '🥚 起始 %.2f 枚' % (st['egg_start'] or 0))

        # ---------- 第一步：判断是否该先答题 ----------
        need_quiz_first = False
        if mode in ('auto', 'all', 'million') and DO_MILLION:
            if self.quiz_window():
                # 先看一眼场次，可进才抢
                ok_quiz = self.quiz_ready()
                if ok_quiz:
                    need_quiz_first = True
                    say(self.tag, '⚡ 答题时间到，优先抢答')
                else:
                    say(self.tag, 'ℹ️ 答题场次未就绪，改为先做日常')
            else:
                # 不在窗口内，顺便试一次（可能已开场且还有名额）
                if self.quiz_ready():
                    need_quiz_first = True
                    say(self.tag, '⚡ 发现可答场次，先答题')
                else:
                    say(self.tag, 'ℹ️ 非答题时间，先做日常')

        if need_quiz_first:
            self.run_quiz()
            time.sleep(1.5)

        # ---------- 第二步：日常（签到 / 任务 / 喂鸡） ----------
        if mode in ('auto', 'all', 'daily', 'quiz-fallback'):
            self.do_sign()
            time.sleep(random.uniform(1, 2))
            tasks = self.pending_tasks()
            if tasks:
                if 'share_group' in tasks:
                    self.task_share()
                    time.sleep(random.uniform(1, 2))
                if 'add_shortcut' in tasks:
                    self.task_shortcut()
                    time.sleep(random.uniform(1, 2))
            self.feed_all()

        # ---------- 第三步：学习 ----------
        if mode in ('auto', 'all', 'study') and STUDY_TIMES > 0:
            self.do_study()

        # ---------- 第四步：如果刚才没答，最后再补一次 ----------
        if not need_quiz_first and mode in ('auto', 'all') and DO_MILLION:
            if self.quiz_ready():
                say(self.tag, '⚡ 日常完成，补答一次')
                self.run_quiz()

        time.sleep(1.5)
        st['egg_end'] = self.eggs()
        if st['egg_end'] is not None:

            say(self.tag, '🥚 最终 %.2f 枚' % st['egg_end'])
        return st


# ------------------------------------------------------------------ 推送
def notify(title, content):
    if os.environ.get('YL_NOTIFY') == '0':
        return
    if os.environ.get('QYWX_KEY'):
        try:
            requests.post('https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=%s'
                          % os.environ['QYWX_KEY'],
                          json={'msgtype': 'text', 'text': {'content': title + '\n' + content}},
                          timeout=10)
            return
        except Exception:
            pass
    try:
        base = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, base)
        import sendNotify
        sendNotify.sendNotify(title, content)
    except Exception:
        pass


def summary(rows):
    lines = ['🐔 乐学先锋 今日战报',
             datetime.now(CST).strftime('%Y-%m-%d %H:%M')]
    total = 0.0
    for name, st in rows:
        if st.get('fatal'):
            lines.append('❌ %s：%s' % (name, st['fatal']))
            continue
        gain = 0.0
        if st['egg_start'] is not None and st['egg_end'] is not None:
            gain = round(st['egg_end'] - st['egg_start'], 2)
            total += gain
        bits = []
        if st['sign'] == '成功':
            bits.append('签到+%.2f' % st['sign_rw'])
        elif st['sign'] == '已签':
            bits.append('已签')
        if st['share']:
            bits.append('分享')
        if st['shortcut']:
            bits.append('桌面')
        if st['feed']:
            bits.append('喂鸡%d次' % st['feed'])
        if st['study']:
            bits.append('学习%d次' % st['study'])
        if st['answer']:
            bits.append('答题%d题' % st['answer'])
        lines.append('✅ %s  +%.2f（%s）现%.2f枚'
                     % (name, gain, ' '.join(bits) or '无动作', st['egg_end'] or 0))
    lines.append('—' * 20)
    lines.append('🥚 合计 +%.2f 枚' % total)
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser(description='乐学先锋养鸡助手')
    ap.add_argument('mode', nargs='?', default='auto',
                    choices=['auto', 'all', 'daily', 'study', 'million'])
    ap.add_argument('--token', help='直接给 Token 调试')
    args = ap.parse_args()

    raw = (args.token or os.environ.get('lxxf_gpt') or os.environ.get('LXXF_GPT')
           or os.environ.get('ylkt_gpt') or '')
    accounts = read_accounts(raw)
    print('=' * 52)
    print('乐学先锋 · 养鸡助手  |  模式：%s' % args.mode)
    print('🧭 答题窗口：每天 %d:00 起 %d 分钟内' % (QUIZ_HOUR, QUIZ_WINDOW_MIN))
    print('账号数：%d' % len(accounts))
    print('=' * 52)
    if not accounts:
        print('❌ 未配置变量 lxxf_gpt')
        print('   格式：备注#Token')
        return

    rows = []
    for i, (name, token) in enumerate(accounts):
        sess = Session(name, token)
        try:
            st = sess.run(args.mode)
        except Exception as e:
            st = dict(sess.log)
            st['fatal'] = '异常：%s' % str(e)[:60]
        rows.append((name, st))
        if i < len(accounts) - 1:
            time.sleep(random.uniform(4, 8))

    print()
    print('=' * 52)
    text = summary(rows)
    print(text)
    notify('乐学先锋', text)


if __name__ == '__main__':
    main()
