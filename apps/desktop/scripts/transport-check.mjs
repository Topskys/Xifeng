/* 传输层验证（极简，不引入测试框架，不装依赖）：
 *   node scripts/transport-check.mjs
 *
 * 用例 A：window 上没有 __TAURI__ → transport === "http"，每个方法仍打原有 fetch(path)
 * 用例 B：window.__TAURI__ 存在     → transport === "tauri"，走 invoke("py_call", {method, params})，不发 fetch
 * 用例 C：IPC {ok:false,error} 转成 Error
 * 用例 D：只有 __TAURI_INTERNALS__ 也能判为 tauri
 *
 * transport 在模块加载时定值，所以用**独立子进程**跑每个用例，避免 Node 模块缓存串味。
 * 依赖 Node 22.6+ 的 --experimental-strip-types（Node 24 默认开启）。
 */
import assert from "node:assert/strict"
import { spawnSync } from "node:child_process"
import { fileURLToPath } from "node:url"

async function load() {
  const { api } = await import("../src/api/client.ts")
  const { transport } = await import("../src/api/transport.ts")
  return { api, transport }
}

async function runCase(name) {
  globalThis.window = globalThis.window ?? {}

  if (name === "A") {
    const calls = []
    globalThis.fetch = async (path, init) => {
      calls.push({ path, method: init?.method ?? "GET", body: init?.body })
      return { ok: true, status: 200, statusText: "OK", json: async () => ({ ok: true, via: "fetch" }) }
    }
    const { api, transport } = await load()
    assert.equal(transport, "http", "没有 __TAURI__ 时 transport 必须是 http")
    await api.bootstrap()
    await api.stats("7d")
    await api.history("all", 20, 50)
    await api.deleteHistory(7)
    await api.saveSettings({ theme: "dark" })
    await api.setTheme("light")
    await api.resetSettings()
    assert.deepEqual(calls.slice(0, 3).map((c) => c.path), [
      "/api/bootstrap", "/api/stats?period=7d", "/api/history?period=all&offset=20&limit=50",
    ], "GET 参数必须拼进 query，与旧行为一致")
    assert.deepEqual(calls[3], { path: "/api/history/delete", method: "POST", body: '{"id":7}' })
    assert.deepEqual(calls[4], { path: "/api/settings/save", method: "POST", body: '{"theme":"dark"}' })
    assert.deepEqual(calls[5], { path: "/api/theme", method: "POST", body: '{"theme":"light"}' })
    assert.deepEqual(calls[6], { path: "/api/settings/reset", method: "POST", body: undefined })
    console.log(`✓ A 无 __TAURI__：transport=http，${calls.length} 次 fetch，path/query/body 一致`)
    return
  }

  const invokes = []
  globalThis.fetch = async () => {
    throw new Error("Tauri 模式下不允许走 fetch")
  }

  if (name === "B") {
    globalThis.window.__TAURI__ = {
      core: {
        invoke: async (cmd, args) => {
          invokes.push({ cmd, args })
          return { ok: true, via: "ipc" }
        },
      },
    }
    const { api, transport } = await load()
    assert.equal(transport, "tauri", "有 __TAURI__ 时 transport 必须是 tauri")
    await api.bootstrap()
    await api.stats("30d")
    await api.history("week", 0, 10)
    await api.deleteHistory(3)
    await api.saveSettings({ theme: "dark" })
    await api.resetSettings()
    await api.setTheme("light")
    await api.modelsFind("sensevoice", ["model.onnx"])
    await api.useModel("C:/m/a")
    await api.toggleAutostart(true)
    await api.prune()
    await api.open("__data__")
    await api.checkUpdate()
    const pyCalls = invokes.filter((i) => i.cmd === "py_call")
    assert.deepEqual(pyCalls.map((i) => i.args.method), [
      "bootstrap", "stats", "history", "history_delete", "settings_save", "settings_reset",
      "theme", "models_find", "models_use", "prune", "open", "check_update",
    ], "path → method 映射必须与 ipc-contract.md 方法表一致")
    assert.deepEqual(invokes.filter((i) => i.cmd === "autostart_cmd").map((i) => i.args), [{ enabled: true }],
      "自启归壳管（D16）：走 autostart_cmd，不走 py_call")
    assert.equal(invokes.filter((i) => i.cmd === "voice_reload_settings").length, 2,
      "设置保存/重置后壳热更语音设置")
    assert.deepEqual(pyCalls[2].args.params, { period: "week", offset: 0, limit: 10 })
    assert.deepEqual(pyCalls[3].args.params, { id: 3 })
    console.log(`✓ B 有 __TAURI__：${pyCalls.length} 次 py_call + 1 次 autostart_cmd + 2 次热更，0 次 fetch`)
    return
  }

  if (name === "C") {
    globalThis.window.__TAURI__ = {
      core: { invoke: async () => ({ ok: false, error: "数据库打开失败" }) },
    }
    const { api } = await load()
    await assert.rejects(() => api.bootstrap(), /数据库打开失败/, "错误要和 fetch 分支同样抛 Error")
    console.log("✓ C IPC 错误信封 {ok:false,error} 转成 Error")
    return
  }

  if (name === "D") {
    let internalCalls = 0
    globalThis.window.__TAURI_INTERNALS__ = {
      invoke: async () => {
        internalCalls += 1
        return {}
      },
    }
    const { api, transport } = await load()
    assert.equal(transport, "tauri")
    await api.prune()
    assert.equal(internalCalls, 1)
    console.log("✓ D 只有 __TAURI_INTERNALS__ 时同样判定为 tauri")
    return
  }

  throw new Error(`未知用例：${name}`)
}

if (process.argv[2]) {
  await runCase(process.argv[2])
} else {
  for (const name of ["A", "B", "C", "D"]) {
    const r = spawnSync(process.execPath, [fileURLToPath(import.meta.url), name], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "pipe"],
    })
    process.stdout.write(r.stdout)
    if (r.status !== 0) {
      process.stderr.write(r.stderr)
      process.exit(r.status ?? 1)
    }
  }
  console.log("\n全部通过")
}
