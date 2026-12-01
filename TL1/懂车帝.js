#!/usr/bin/env node
/**
 * 懂车帝 · 签到＋每日任务
 *
 * 环境变量：dcd_gpt
 * 老格式（短链）：备注#sessionid=xxx;sid_tt=xxx;uid_tt=xxx;install_id=xxx;user_id=xxx;device_id=xxx;iid=xxx;x-tt-token=xxx
 * 新格式（完整cookie）：备注#Cookie=<完整cookie>;x-tt-token=..;user_id=..;x-argus-long=..
 * 短链是没抓到包砸壳AI分析自己拼接的cookie
 * cookie抓包api5-normal-sinfonlineb.dcarapi.com 下的cookie
 * 
 * 功能：每日签到 + 浏览任务
 *
 * 定时
 * cron 16 6 * * * 每天一次
 * 
 * 说明：
 *   - x-argus / x-ladon / x-gorgon 默认用固定短签名，x-khronos 用当前时间戳
 *   - 变量里带 x-*-long 时，原样透传长签名并走 c 域名
 *   - POST 需要 x-ss-stub = MD5(body) 大写
 *   - 签到返回 status=50006 时看 prompts 字段（"今日已签到"），不是失败
 */

const https = require('https');
const zlib = require('zlib');
const crypto = require('crypto');

// ========== 配置 ==========
const ENV_NAME = 'dcd_gpt';
const API_BASE = 'api5-normal-sinfonlineb.dcarapi.com';
const API_BASE_C = 'api5-normal-sinfonlinec.dcarapi.com';

const X_ARGUS = 'V8kLaw==';
const X_LADON = 'awvJVw==';
const X_GORGON = '840420190000f8';

const PATH_SCORE_HEAD = '/motor/score/api/new_score_head';
const PATH_SCORE_TASK = '/motor/score/api/query_score_task';
const PATH_SUBMIT_BROWSE = '/motor/score/api/submit_browse_task';
const PATH_SIGN_IN = '/motor/score/api/new_sign_in';

const FALLBACK_BROWSE_TASKS = [
    { id: 1000184, name: '查看懂车排行榜' },
    { id: 1000185, name: '浏览并使用车型库' },
    { id: 1000186, name: '浏览车友圈' },
    { id: 1000212, name: '浏览公开课' },
    { id: 1000217, name: '浏览DKGP卡丁车大奖赛' },
    { id: 1000218, name: '浏览车友共鸣计划' },
    { id: 1000187, name: '浏览汽车消费节页面(兜底)' },
];

const UA = 'AutoMobile 9.0.0 rv:9.0.0.03 (iPhone; iOS 16.3; zh_CN) Cronet';

// ========== 工具 ==========
function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }
function log(acc, ...args) {
    const t = new Date().toTimeString().slice(0, 8);
    console.log(`[${t}][${acc}] ` + args.join(' '));
}
function randomSleep(minSec = 2, maxSec = 5) {
    return sleep(Math.floor((minSec + Math.random() * (maxSec - minSec)) * 1000));
}
function parseParams(str) {
    const out = {};
    str.split(';').forEach(item => {
        const s = item.trim();
        if (!s) return;
        const i = s.indexOf('=');
        if (i < 0) return;
        out[s.slice(0, i).trim()] = s.slice(i + 1).trim();
    });
    return out;
}

// ========== 请求 ==========
function request(acc, opt) {
    return new Promise((resolve) => {
        const q = {
            device_platform: 'iphone',
            os_version: '16.3',
            aid: '36',
            app_name: 'automobile',
            version_code: '900',
            request_tag_from: 'lynx',
            ac: 'wifi',
            device_id: acc.p.device_id || '',
            iid: acc.p.iid || acc.p.install_id || '',
            user_id: acc.p.user_id || '',
            ...(opt.query || {}),
        };
        const qs = Object.entries(q).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&');

        const hasLong = !!(acc.p['x-argus-long'] && acc.p['x-ladon-long'] && acc.p['x-gorgon-long']);
        const headers = {
            'User-Agent': UA,
            'Cookie': acc.cookie,
            'Accept': 'application/json',
            'Accept-Encoding': 'gzip, deflate, br',
        };
        if (hasLong) {
            headers['x-argus'] = acc.p['x-argus-long'];
            headers['x-ladon'] = acc.p['x-ladon-long'];
            headers['x-gorgon'] = acc.p['x-gorgon-long'];
            headers['x-khronos'] = acc.p['x-khronos-long'] || String(Math.floor(Date.now() / 1000));
            if (acc.p['x-helios-long']) headers['x-helios'] = acc.p['x-helios-long'];
            if (acc.p['x-medusa-long']) headers['x-medusa'] = acc.p['x-medusa-long'];
        } else {
            headers['x-argus'] = X_ARGUS;
            headers['x-ladon'] = X_LADON;
            headers['x-gorgon'] = X_GORGON;
            headers['x-khronos'] = String(Math.floor(Date.now() / 1000));
        }
        if (acc.p['x-tt-token']) headers['x-tt-token'] = acc.p['x-tt-token'];

        let payload = null;
        if (opt.body !== undefined) {
            payload = JSON.stringify(opt.body);
            headers['Content-Type'] = 'application/json; charset=UTF-8';
            headers['sdk-version'] = '2';
            headers['x-ss-dp'] = '36';
            headers['x-ss-stub'] = crypto.createHash('md5').update(payload, 'utf8').digest('hex').toUpperCase();
            headers['Content-Length'] = Buffer.byteLength(payload);
        }

        const req = https.request({
            hostname: hasLong ? API_BASE_C : API_BASE,
            path: `${opt.path}?${qs}`,
            method: opt.method || 'GET',
            headers,
            timeout: 20000,
        }, res => {
            const chunks = [];
            res.on('data', c => chunks.push(c));
            res.on('end', () => {
                let buf = Buffer.concat(chunks);
                const enc = res.headers['content-encoding'];
                try {
                    if (enc === 'gzip') buf = zlib.gunzipSync(buf);
                    else if (enc === 'deflate') buf = zlib.inflateSync(buf);
                    else if (enc === 'br') buf = zlib.brotliDecompressSync(buf);
                } catch (e) { /* 忽略 */ }
                const txt = buf.toString('utf8');
                if (process.env.DCD_DEBUG) {
                    console.log('[DEBUG]', res.statusCode, enc, 'cookieLen=' + acc.cookie.length,
                        'raw=' + txt.slice(0, 100));
                }
                try {
                    resolve(JSON.parse(txt));
                } catch (e) {
                    resolve({ status: -1, message: 'parse error', raw: txt.slice(0, 200) });
                }
            });
        });
        req.on('error', e => resolve({ status: -1, message: e.message }));
        req.on('timeout', () => { req.destroy(); resolve({ status: -1, message: 'timeout' }); });
        if (payload) req.write(payload);
        req.end();
    });
}

// ========== 业务 ==========
async function getScore(acc) {
    const j = await request(acc, { path: PATH_SCORE_HEAD });
    if (Number(j.status) === 0) {
        const hd = ((j.data || {}).head_data) || {};
        return hd.score_amount;
    }
    return null;
}

async function getTasks(acc) {
    const j = await request(acc, { path: PATH_SCORE_TASK });
    if (Number(j.status) !== 0) return null;
    const d = j.data || {};
    const daily = (d.daily_task_info || {}).task_list || [];
    const fresh = (d.freshman_task_info || {}).task_list || [];
    const limit = (d.get_score_task_info || {}).task_list || [];
    const rest = (d.guide || {}).rest_award;
    return { daily, fresh, limit, rest };
}

async function doSignIn(acc) {
    const j = await request(acc, { path: PATH_SIGN_IN, method: 'POST', body: {} });
    const st = Number(j.status);
    const prompts = j.prompts || '';
    const msg = j.message || '';
    if (st === 0) {
        const gain = ((j.data || {}).score_amount) || ((j.data || {}).today_received_score) || '';
        return { ok: true, msg: `签到成功${gain ? ' +' + gain : ''}` };
    }
    if (prompts.includes('已签') || msg.includes('已签')) {
        return { ok: true, already: true, msg: '今日已签到' };
    }
    return { ok: false, msg: prompts || msg || String(st) };
}

async function submitBrowse(acc, taskId) {
    return request(acc, {
        path: PATH_SUBMIT_BROWSE,
        method: 'POST',
        body: { task_id: Number(taskId), schema: '' },
    });
}

// ========== 单账号 ==========
async function runAccount(acc) {
    const r = { name: acc.name, ok: false, before: null, after: null, done: [], skip: [], fail: [], notes: [] };

    log(acc.name, '================ 开始 ================');

    r.before = await getScore(acc);
    log(acc.name, `💰 当前积分：${r.before === null ? '查询失败' : r.before}`);

    const sres = await doSignIn(acc);
    if (sres.ok) {
        r.sign = sres.already ? '已签' : '成功';
        log(acc.name, `📅 签到：${sres.msg}`);
    } else {
        r.sign = '失败';
        log(acc.name, `📅 签到失败：${sres.msg}`);
    }
    await randomSleep(1, 3);

    const t = await getTasks(acc);
    if (t) {
        log(acc.name, `📋 日常任务 ${t.daily.length} 个 ｜ 新手任务 ${t.fresh.length} 个 ｜ 可领 ${t.rest}`);
    } else {
        log(acc.name, '⚠️ 任务列表获取失败');
    }

    const browseTasks = [];
    if (t) {
        for (const x of t.daily) {
            if (Number(x.type) === 22) {
                const doneNum = Number(x.complete_num) || 0;
                const maxNum = Number(x.max_complete_num) || 1;
                if (doneNum < maxNum) browseTasks.push({ id: x.id, name: x.title || String(x.id) });
                else r.skip.push(x.title || String(x.id));
            }
        }
    }
    if (!browseTasks.length && (!t || !t.daily.length)) {
        browseTasks.push(...FALLBACK_BROWSE_TASKS);
        r.notes.push('使用兜底任务清单');
    }

    const FESTIVAL_ID = 1000187;
    if (!browseTasks.some(x => Number(x.id) === FESTIVAL_ID)) {
        browseTasks.push({ id: FESTIVAL_ID, name: '浏览汽车消费节页面(兜底)', blind: true });
    }

    log(acc.name, `🎯 待做浏览任务 ${browseTasks.length} 个`);

    for (const task of browseTasks) {
        const res = await submitBrowse(acc, task.id);
        const st = Number(res.status);
        const msg = (res.message || '') || '';
        if (st === 0) {
            r.done.push(task.name);
            log(acc.name, `   ✅ ${task.name} +5`);
        } else if (msg.includes('已') || msg.includes('重复') || (res.prompts || '').includes('已')) {
            r.skip.push(task.name);
            log(acc.name, `   ℹ️ ${task.name} 已完成`);
        } else if (task.blind) {
            log(acc.name, `   - ${task.name} 服务端未下发，跳过`);
        } else {
            r.fail.push(`${task.name}:${msg || st}`);
            log(acc.name, `   ❌ ${task.name} ${msg || st}`);
        }
        await randomSleep(2, 5);
    }

    await sleep(1000);
    r.after = await getScore(acc);
    if (r.before !== null && r.after !== null) {
        r.gain = r.after - r.before;
        log(acc.name, `💰 积分：${r.before} → ${r.after}（+${r.gain}）`);
    } else {
        log(acc.name, `💰 当前积分：${r.after}`);
    }

    r.ok = true;
    log(acc.name, '================ 完成 ================');
    return r;
}

// ========== 推送 ==========
async function notify(title, content) {
    const key = process.env.QYWX_KEY || '';
    if (!key) {
        console.log('⚠️ 未配置 QYWX_KEY，跳过推送');
        return;
    }
    const body = JSON.stringify({
        msgtype: 'text',
        text: { content: `🔔 ${title}\n${'-'.repeat(20)}\n${content}\n\n统计时间：${new Date().toTimeString().slice(0, 5)}` }
    });
    return new Promise(resolve => {
        const req = https.request({
            hostname: 'qyapi.weixin.qq.com',
            path: `/cgi-bin/webhook/send?key=${key}`,
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) },
            timeout: 15000,
        }, res => {
            const chunks = [];
            res.on('data', c => chunks.push(c));
            res.on('end', () => {
                try {
                    const j = JSON.parse(Buffer.concat(chunks).toString());
                    console.log(j.errcode === 0 ? '🚀 推送成功' : `❌ 推送失败：${j.errmsg}`);
                } catch (e) { console.log('❌ 推送解析失败'); }
                resolve();
            });
        });
        req.on('error', e => { console.log(`💥 推送异常：${e.message}`); resolve(); });
        req.write(body);
        req.end();
    });
}

function buildReport(results) {
    const lines = ['【懂车帝 · 每日任务】'];
    for (const r of results) {
        if (!r.ok) { lines.push(`❌ ${r.name}：${r.parseError || '执行失败'}`); continue; }
        const gain = (r.gain !== undefined && r.gain !== null) ? `+${r.gain}` : '-';
        lines.push(`${r.name}  ✅ 积分 ${r.before} → ${r.after}（${gain}）`);
        if (r.sign) lines.push(`   📅 签到：${r.sign}`);
        if (r.done.length) lines.push(`   🎯 完成 ${r.done.length} 个：${r.done.slice(0, 3).join('、')}${r.done.length > 3 ? ' 等' : ''}`);
        if (r.skip.length) lines.push(`   ⏭️ 跳过 ${r.skip.length} 个（已完成）`);
        if (r.fail.length) lines.push(`   ⚠️ 失败 ${r.fail.length} 个`);
        if (r.notes.length) lines.push(`   ℹ️ ${r.notes.join('；')}`);
    }
    return lines.join('\n');
}

// ========== 变量解析 ==========
function parseAccount(line, idx) {
    const s = line.trim();
    if (!s) return null;

    // 备注：优先取 # 之前；没有 # 但直接以 Cookie= 开头则用默认名
    const hashAt = s.indexOf('#');
    const name = (hashAt > 0 ? s.slice(0, hashAt).trim() : '') || `账号${idx}`;

    // 参数段
    let body = hashAt >= 0 ? s.slice(hashAt + 1) : s;
    if (body.includes('|')) body = body.replace(/\|/g, ';');   // 简版竖线
    if (body.startsWith('Cookie=')) body = body;               // 新格式

    const p = {};
    let cookie = '';

    if (body.includes('Cookie=')) {
        // ===== 新格式：Cookie 内部含 '=' 和 ';'，按外层字段名定位结束位置 =====
        const st = body.indexOf('Cookie=') + 7;
        let end = body.length;
        for (const k of [';user_id=', ';iid=', ';device_id=', ';x-argus-long=', ';x-tt-token=']) {
            const i = body.indexOf(k, st);
            if (i >= 0 && i < end) end = i;
        }
        cookie = body.slice(st, end);
        Object.assign(p, parseParams(body.slice(end).replace(/^;/, '')));
    } else {
        // ===== 老格式：整串就是 Cookie（key=value;key=value） =====
        cookie = body;
        Object.assign(p, parseParams(body));
    }

    // 去重 + 清洗
    const seen = {};
    cookie = cookie.split(';').map(x => x.trim()).filter(x => {
        if (!x) return false;
        const k = x.split('=')[0].toLowerCase();
        if (!k || seen[k]) return false;
        seen[k] = 1;
        return true;
    }).join('; ');

    // x-tt-token 兜底：Cookie 里带了就抽出来
    if (!p['x-tt-token']) {
        const m = cookie.match(/(?:^|;\s*)x-tt-token=([^;]+)/i);
        if (m) p['x-tt-token'] = m[1].trim();
    }
    // x-*-long 兜底：变量里写成 x-argus 也认
    for (const k of ['x-argus', 'x-ladon', 'x-gorgon', 'x-khronos', 'x-helios', 'x-medusa']) {
        if (!p[k + '-long'] && p[k]) p[k + '-long'] = p[k];
    }
    // user_id / iid 从 cookie 里补
    for (const k of ['user_id', 'iid', 'device_id']) {
        if (!p[k]) {
            const m = cookie.match(new RegExp('(?:^|;\\s*)' + k + '=([^;]+)', 'i'));
            if (m) p[k] = m[1].trim();
        }
    }

    // 关键凭证校验：缺 sessionid / x-tt-token 时必然 10011
    const missing = [];
    if (!/\bsessionid=/.test(cookie)) missing.push('sessionid');
    if (!p['x-tt-token']) missing.push('x-tt-token');

    return { name, p, cookie, missing };
}

// ========== 主流程 ==========
async function main() {
    // 只去掉换行（部分平台会折行），不要用正则切 ';'，否则会误伤 Cookie
    const raw = (process.env[ENV_NAME] || '').replace(/[\r\n]+/g, '').trim();
    if (!raw) {
        console.log(`❌ 未设置环境变量 ${ENV_NAME}`);
        console.log(`格式：${ENV_NAME}="备注#sessionid=xxx;sid_tt=xxx;user_id=xxx;device_id=xxx;iid=xxx;x-tt-token=xxx"`);
        return;
    }

    const accounts = [];
    for (const line of raw.split('&')) {
        const acc = parseAccount(line, accounts.length + 1);
        if (acc) accounts.push(acc);
    }

    if (!accounts.length) {
        console.log('❌ 没有可用账号');
        return;
    }

    if (process.env.DCD_DEBUG) {
        for (const a of accounts) {
            console.log(`[PARSE] ${a.name} cookieLen=${a.cookie.length} tt=${a.p['x-tt-token'] ? a.p['x-tt-token'].length : 0} long=${!!a.p['x-argus-long']}`);
        }
    }

    console.log(`共 ${accounts.length} 个账号\n`);

    const results = [];
    for (let i = 0; i < accounts.length; i++) {
        const acc = accounts[i];
        console.log(`📱 账号 ${i + 1}/${accounts.length}`);
        if (acc.missing && acc.missing.length) {
            console.log(`❌ ${acc.name} 变量不完整，缺少：${acc.missing.join('、')}`);
            console.log(`   （${ENV_NAME} 变量被平台截断，或只粘贴了部分内容）`);
            console.log(`   当前 cookie 长度：${acc.cookie.length}`);
            results.push({ name: acc.name, ok: false, parseError: '变量不完整：缺 ' + acc.missing.join('、') });
            continue;
        }
        try {
            results.push(await runAccount(acc));
        } catch (e) {
            console.log(`❌ ${acc.name} 异常：${e.message}`);
            results.push({ name: acc.name, ok: false });
        }
        if (i < accounts.length - 1) await sleep(3000);
    }

    const text = buildReport(results);
    console.log(`\n${'='.repeat(50)}\n${text}\n${'='.repeat(50)}`);
    await notify('懂车帝每日任务', text);
}

main();
