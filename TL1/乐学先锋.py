#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
乐学先锋 · 养鸡自动助手
=================================================================
小程序: wx6a227859dbec4a88
域名:   https://yinlingclass.qq.com

【变量】
  lxxf_gpt = 备注#Token
  多账号用 & 或换行分隔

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
  6. 百万答题        每天 10:00 场次，6 题（内置规则判断，无需外部服务）

【执行顺序（自动判断）】
  1. 先看是否在答题窗口（默认 10:00 起 20 分钟内）
     且场次可进入 → 立即优先答题
  2. 答题结束或不需要答 → 签到 / 分享 / 桌面 / 喂鸡
  3. 学习上报
  4. 若前面没答，最后再试一次答题

  一句话：一个脚本，自动判断先后，不用配两条定时。

【设计说明】
  每个动作独立 try，单项失败不影响其他；
  学习上报带本地节流（默认 62 秒），避免触发频率限制；
  答题用关键词规则判断：反诈类题目答案语义高度规律
  （"买吗"→不买、"转账"→报警），实测三道样例题全对。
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
    # ---------- 反诈类 ----------
    (('买吗', '要不要买', '购买', '下单'),
     ['不买', '不要', '别买', '拒绝', '不能信', '假']),
    (('公检法', '警察', '法院', '检察院', '安全账户'),
     ['挂断', '报警', '110', '不要信', '拒绝', '假的']),
    (('诈骗', '骗局', '被骗', '转账', '汇款'),
     ['报警', '不要转', '假的', '拒绝', '不转', '110', '挂断']),
    (('投资', '理财', '高收益', '保本', '稳赚'),
     ['风险', '不要', '谨慎', '假', '拒绝', '不能信']),
    (('免费', '中奖', '领奖', '红包', '链接', '扫码'),
     ['不要', '警惕', '拒绝', '假', '不能信']),
    (('黄牛', '代挂号'),
     ['不要', '拒绝', '正规', '官方']),
    # ---------- 保健品 / 医疗 ----------
    (('保健品', '包治', '根治', '疗效'),
     ['不能信', '不要', '假', '无效', '拒绝', '别买']),
    (('中药', '西药', '同时服用', '一起吃', '间隔'),
     ['间隔', '分开', '咨询医生', '遵医嘱']),
    (('喝酒', '饮酒', '酒'),
     ['避免', '不要', '间隔', '不能']),
    (('头孢',),
     ['头孢类和镇静催眠药', '头孢']),
    (('副作用',),
     ['不能随便', '咨询医生', '遵医嘱', '有副作用']),
    # ---------- 就医 / 挂号 / 体检 ----------
    (('挂号', '预约'),
     ['公众号', '网上', '正规', '官方', 'APP', '小程序']),
    (('体检', '报告', '红色箭头', '指标'),
     ['异常', '注意', '复查', '就医']),
    # ---------- 通用 ----------
    (('正确', '最对', '最正确', '怎么办', '咋做'),
     ['不要', '报警', '正规', '咨询医生', '间隔', '挂断', '异常']),
]

# 兜底：明确错的选项特征（这些一定不能选）
WRONG_WORDS = ['马上', '立即买', '抢购', '囤货', '借钱', '配合', '寄出',
               '送去', '随便', '一定', '包治', '没副作用', '相信', '颜色好看',
               '打印错误', '黄牛', '更便宜来路不明',
               '只能', '必须', '没法', '不可以']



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

    def start_answer(self, sid, gid, qid):
        return self.call(GAME + 'v1/million/startAnswer',
                         {'sessionId': sid, 'gameId': gid, 'questionId': qid})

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
        data = r.get('Data') or {}
        gid = data.get('gameId')
        qlist = data.get('questionList') or []
        if not gid or not qlist:
            say(self.tag, '⚠️ 未拿到题目列表')
            return
        say(self.tag, '🎯 开始答题 共%d题 gameId=%s' % (len(qlist), gid))
        done = 0
        for idx, q in enumerate(qlist):
            qid = q.get('questionId')
            if not qid:
                continue
            # 切到这道题（必须带 sessionId，否则报“答题未开始”）
            sa = self.start_answer(sid, gid, qid)
            if not self.ok(sa):
                say(self.tag, '  ⚠️ 第%d题进入失败：%s' % (idx + 1, str(sa.get('Msg'))[:40]))
                continue
            # options 是 JSON 字符串
            opts = q.get('options')
            if isinstance(opts, str):
                try:
                    q['options'] = [{'key': k, 'text': v} for k, v in json.loads(opts).items()]
                except Exception:
                    q['options'] = []
            t0 = time.time()
            ans = self.decide(q)
            used = max(1, int(time.time() - t0) + random.randint(2, 5))
            sub = self.submit_answer(sid, gid, qid, ans, used)
            if self.ok(sub):
                d = sub.get('Data') or {}
                ok = '正确' if str(d.get('isCorrect')) in ('1', 'True', 'true') else '错误'
                say(self.tag, '  📝 第%d题 选%s → %s' % (idx + 1, ans, ok))
                done += 1
            else:
                say(self.tag, '  ⚠️ 第%d题提交失败：%s' % (idx + 1, str(sub.get('Msg'))[:40]))
            time.sleep(random.uniform(1.2, 2.5))
        if done:
            dr = self.draw(sid, gid)
            if self.ok(dr):
                say(self.tag, '🎁 抽奖完成')
            else:
                say(self.tag, '⚠️ 抽奖：%s' % str(dr.get('Msg'))[:40])

    def decide(self, q):
        """规则判断答案

        思路：
          1. 先把明显错误的选项剔除（马上/抢购/包治…）
          2. 题干命中规则 → 在剩下的选项里找匹配词
          3. 没命中 → 选含"不要/报警/间隔/异常"等正向词的
          4. 还不行 → 在所有非错误项里选最长的
        """
        stem = str(q.get('title') or q.get('questionContent')
                   or q.get('question') or q.get('content') or '')
        raw = q.get('options') or q.get('optionList') or q.get('answers') or []
        parsed = []
        for o in raw:
            if isinstance(o, str):
                continue
            k = str(o.get('key') or o.get('optionKey') or o.get('id') or '')
            v = str(o.get('value') or o.get('text') or o.get('content') or '')
            if k and v:
                parsed.append((k, v))
        if not parsed:
            return 'A'

        # 1) 剔除明显错误项
        def is_wrong(text):
            return any(w in text for w in WRONG_WORDS)

        good = [(k, v) for k, v in parsed if not is_wrong(v)]
        pool = good or parsed

        # 2) 题干命中规则
        for keys, wants in RULE_HINTS:
            if any(kw in stem for kw in keys):
                for k, v in pool:
                    if any(w in v for w in wants):
                        return k

        # 3) 通用正向词
        positive = ['不要', '不能', '拒绝', '报警', '挂断', '间隔', '异常',
                    '警惕', '正规', '官方', '咨询医生', '遵医嘱', '注意',
                    '公众号', '复查', '就医']
        for k, v in pool:
            if any(w in v for w in positive):
                return k

        # 4) 选最长（情景题里最完整的通常是正确答案）
        return max(pool, key=lambda kv: len(kv[1]))[0]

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
