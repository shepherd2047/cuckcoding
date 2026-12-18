-- cuckcoding: replay your agent's edits (events.jsonl) as hand-typed code. Standalone nvim config, no plugins.
-- Env: CUCKCODING_REPLAY=<minutes>  CUCKCODING_EVENTS=<path>  CUCKCODING_HOME=<dir>
--      CUCKCODING_DEBUG=<logfile>  CUCKCODING_SPEED=<n, 1=human>  CUCKCODING_DUMP=<file> (test: dump buffer + quit when idle)
--      CUCKCODING_NO_TERMINAL=1 (shell commands as one activity line instead of a terminal scene; the launcher
--      sets it from the saved `cuckcoding --no-terminal` setting)
vim.cmd("syntax on")
vim.cmd("filetype plugin on")
vim.o.termguicolors = true
pcall(vim.cmd, "colorscheme habamax")
vim.o.number = true
vim.o.swapfile = false
vim.o.backup = false
vim.o.writebackup = false
vim.o.undofile = false
vim.o.shada = ""
vim.o.scrolloff = 999 -- keeps the cursor line centered
vim.o.wrap = true -- narrow side panels: wrap instead of horizontal scroll
vim.o.linebreak = true
vim.o.breakindent = true
vim.o.cursorline = true
vim.o.showcmd = false
vim.o.showmode = false
vim.o.ruler = false
vim.o.laststatus = 0
vim.o.mouse = ""
vim.opt.shortmess:append("I")
vim.o.tabstop = 4
vim.o.shiftwidth = 4

local uv = vim.uv or vim.loop
local HOME = (uv.os_homedir and uv.os_homedir()) or os.getenv("HOME") or os.getenv("USERPROFILE") or ""
HOME = HOME:gsub("\\", "/")
local DATA = os.getenv("CUCKCODING_HOME") or (HOME .. "/.cuckcoding")
local EVENTS = os.getenv("CUCKCODING_EVENTS") or (DATA .. "/events.jsonl")
local DEBUG = os.getenv("CUCKCODING_DEBUG")
local REPLAY = tonumber(os.getenv("CUCKCODING_REPLAY") or "")
local SPEED = math.max(0.1, tonumber(os.getenv("CUCKCODING_SPEED") or "1") or 1)
local DUMP = os.getenv("CUCKCODING_DUMP")
local processed = 0
local DEFAULT_IDLE = "waiting for your agent to do your job…"
local idle_msg = os.getenv("CUCKCODING_BANNER") or DEFAULT_IDLE

local function dbg(msg)
  if not DEBUG then return end
  local f = io.open(DEBUG, "a")
  if f then f:write(os.date("%H:%M:%S ") .. msg .. "\n"); f:close() end
end

-- agent text (paths, labels, summaries) must never reach the UI raw: control characters, C1 controls and bidi
-- overrides become visible text. One-liners only (newlines too).
local function san(s)
  s = tostring(s == nil and "" or s)
  s = s:gsub("%c", function(c) return string.format("\\x%02x", c:byte()) end)
  s = s:gsub("\194([\128-\159])", function(c) return string.format("\\x%02x", c:byte()) end)
  s = s:gsub("\226\128([\170-\174])", function(c) return string.format("\\u%04x", 0x2000 + c:byte() - 128) end)
  s = s:gsub("\226\129([\166-\169])", function(c) return string.format("\\u%04x", 0x2040 + c:byte() - 128) end)
  return s
end

-- a short visible message (errors, "skipped N"); shown in the winbar for a few seconds
local notice, notice_t = "", 0
local function set_notice(msg)
  notice, notice_t = san(msg), uv.hrtime()
end

math.randomseed(os.time() + (uv.hrtime() % 100000))

vim.api.nvim_set_hl(0, "LtDel", { bg = "#6b1d1d", fg = "#ffb4b4" })
vim.api.nvim_set_hl(0, "LtNew", { bg = "#1d4d2b" })
vim.api.nvim_set_hl(0, "LtIdle", { fg = "#8a8a8a", italic = true })
vim.api.nvim_set_hl(0, "LtPrompt", { fg = "#7fd787", bold = true }) -- terminal scene: the prompt
vim.api.nvim_set_hl(0, "LtDim", { fg = "#8a8a8a" })                 -- ...running line, "N more lines", block title
vim.api.nvim_set_hl(0, "LtOk", { fg = "#7fd787" })                  -- ...status line
vim.api.nvim_set_hl(0, "LtFail", { fg = "#ff8787" })
vim.api.nvim_set_hl(0, "LtWarn", { fg = "#d7af5f" })
vim.api.nvim_set_hl(0, "WinBar", { bg = "#303030", fg = "#d0d0d0", bold = true })
vim.api.nvim_set_hl(0, "WinBarNC", { bg = "#303030", fg = "#d0d0d0", bold = true })

local win = vim.api.nvim_get_current_win()
local buf = vim.api.nvim_get_current_buf()
vim.bo[buf].buftype = "nofile"
vim.bo[buf].bufhidden = "hide"
vim.bo[buf].swapfile = false
local ns = vim.api.nvim_create_namespace("cuckcoding")

vim.keymap.set("n", "q", "<Cmd>qa!<CR>", { silent = true })
vim.keymap.set("n", "<C-c>", "<Cmd>qa!<CR>", { silent = true })

-- sound: a persistent Python helper reads one sound name per line (see cuckcoding/sound.py) ----------
local snd = { on = false, muted = false, vol = 0.5, stdin = nil, last = 0 }
local winbar -- forward declaration
do
  local src = debug.getinfo(1, "S").source:gsub("^@", "")
  local helper = vim.fn.fnamemodify(src, ":h") .. "/cuckcoding/sound.py"
  if not os.getenv("CUCKCODING_NO_SOUND") and uv.fs_stat(helper) then
    local stdin, stdout = uv.new_pipe(false), uv.new_pipe(false)
    local ok, handle = pcall(uv.spawn, os.getenv("CUCKCODING_PY") or "python3", {
      args = { "-I", helper }, stdio = { stdin, stdout, nil },
    }, function() snd.on = false end)
    if ok and handle then
      snd.stdin = stdin
      stdout:read_start(function(err, data)
        if err or not data then return end
        local a, m, v = data:match("state (%d) (%d) ([%d%.]+)")
        if a then
          snd.on, snd.muted, snd.vol = a == "1", m == "1", tonumber(v) or 0.5
          vim.schedule(function() if winbar then winbar() end end)
        end
      end)
      vim.api.nvim_create_autocmd("VimLeavePre", { callback = function()
        pcall(function() stdin:write("quit\n") end)
        pcall(function() handle:kill("sigterm") end)
      end })
    end
  end
end

local function snd_send(line)
  if snd.stdin then pcall(function() snd.stdin:write(line .. "\n") end) end
end

local silent_now = false -- true while a quiet / bash-derived / git-derived event is shown: those never make sound

local function click(name)
  if not snd.on or snd.muted or silent_now then return end
  local now = uv.hrtime()
  -- Coalesce redraws, leaving accents and phrase timing to the sound helper.
  if now - snd.last < 12e6 then return end
  snd.last = now
  snd_send(name)
end

local function snd_mark()
  if not snd.on then return "" end
  return snd.muted and "🔇 muted" or "🔊"
end

vim.keymap.set("n", "m", function()
  if not snd.on then return end
  snd.muted = not snd.muted
  snd_send("mute " .. (snd.muted and "1" or "0"))
  winbar()
end, { silent = true })
local function snd_vol(d)
  if not snd.on then return end
  snd.vol = math.max(0, math.min(1, math.floor((snd.vol + d) * 100 + 0.5) / 100))
  snd_send("vol " .. snd.vol)
end
vim.keymap.set("n", "-", function() snd_vol(-0.1) end, { silent = true })
vim.keymap.set("n", "+", function() snd_vol(0.1) end, { silent = true })
vim.keymap.set("n", "=", function() snd_vol(0.1) end, { silent = true })

-- state ----------------------------------------------------------------
local queue = {}
local act_log, last_act, last_act_t = {}, "", 0 -- quiet activity lines (Read/Grep/Bash/...): log + winbar only
local cur = { agent = "", file = "", tool = "" }
local last_activity = uv.hrtime()
local showing_idle = false
local showing_log = false
local showing_term = false -- the buffer shows a terminal scene

local function short(p)
  local q = p:gsub("\\", "/")
  if HOME ~= "" and (q == HOME or q:sub(1, #HOME + 1) == HOME .. "/") then return "~" .. q:sub(#HOME + 1) end
  return p
end

function winbar()
  local s
  local w = vim.api.nvim_win_get_width(win)
  local c_agent, c_file, c_tool = san(cur.agent), san(cur.file), san(cur.tool)
  if c_file == "" then
    s = w < 50 and " cuckcoding" or ("  cuckcoding  (" .. #queue .. " queued)")
  elseif w < 70 then -- narrow panel: short header
    local base = c_file:gsub("\\", "/"):match("([^/]+)$") or c_file
    local ag = c_agent
    if vim.fn.strchars(ag) > 14 then ag = vim.fn.strcharpart(ag, 0, 13) .. "…" end
    s = string.format(" %s %s %s", ag, base, c_tool)
    if #queue > 0 and w >= 56 then s = s .. " +" .. #queue end
  else
    s = string.format("  %s   %s   %s   (%d queued)", c_agent, short(c_file), c_tool, #queue)
  end
  if notice ~= "" then
    if (uv.hrtime() - notice_t) < 10e9 then s = s .. "  │ " .. notice else notice = "" end
  end
  if last_act ~= "" and (uv.hrtime() - last_act_t) < 8e9 and w >= 40 then
    local room = w - vim.fn.strdisplaywidth(s) - 8
    if room > 12 then
      local a = san(last_act)
      if vim.fn.strdisplaywidth(a) > room then a = vim.fn.strcharpart(a, 0, room - 1) .. "…" end
      s = s .. "  │ " .. a
    end
  end
  s = s:gsub("%%", "%%%%")
  local mark = snd_mark()
  if mark ~= "" and w >= 30 then s = s .. "%=" .. mark .. " " end
  pcall(function() vim.wo[win].winbar = s end)
end

local function set_lines(lines)
  vim.bo[buf].modifiable = true
  vim.api.nvim_buf_set_lines(buf, 0, -1, false, lines)
end

-- CRLF files (Windows) would leave a "\r" (^M) at the end of every buffer line: work in LF
local function lf(s)
  return type(s) == "string" and (s:gsub("\r\n", "\n")) or s
end

local function read_file(p)
  -- event paths come from agent records: only regular LOCAL files (no UNC / device paths, no FIFOs)
  if type(p) ~= "string" or p == "" or p:find("\0", 1, true) then return nil end
  if p:sub(1, 2) == "\\\\" or p:sub(1, 2) == "//" then return nil end
  local st = uv.fs_stat(p)
  if not st or st.type ~= "file" or st.size > 8 * 1024 * 1024 then return nil end
  local f = io.open(p, "rb")
  if not f then return nil end
  local d = f:read("*a"); f:close()
  return lf(d)
end

local function set_ft(path)
  local ft = vim.filetype.match({ filename = path })
  vim.bo[buf].filetype = ft or ""
  if not ft then vim.bo[buf].syntax = "off" end
end

local function idle_screen()
  showing_idle = true
  showing_log = false
  showing_term = false
  shown_file = nil
  cur = { agent = "", file = "", tool = "" }
  vim.bo[buf].filetype = ""
  vim.bo[buf].syntax = "off"
  local h = vim.api.nvim_win_get_height(win)
  local w = vim.api.nvim_win_get_width(win)
  local msg = idle_msg
  local pad = math.max(0, math.floor((w - 8 - vim.fn.strdisplaywidth(msg)) / 2))
  local lines = {}
  for _ = 1, math.max(0, math.floor(h / 2) - 1) do lines[#lines + 1] = "" end
  lines[#lines + 1] = string.rep(" ", pad) .. msg
  set_lines(lines)
  vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
  vim.api.nvim_buf_add_highlight(buf, ns, "LtIdle", #lines - 1, 0, -1)
  vim.wo[win].number = false
  vim.wo[win].cursorline = false
  winbar()
end

local shown_file = nil -- file whose text is on screen (so a later edit can build on it when disk no longer has the old text)

local function show_text(text, path)
  showing_idle = false
  showing_log = false
  showing_term = false
  shown_file = path
  vim.wo[win].number = true
  vim.wo[win].cursorline = true
  pcall(vim.api.nvim_buf_set_name, buf, path)
  set_ft(path)
  set_lines(vim.split(text, "\n", { plain = true }))
  vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
end

local function buf_text()
  return table.concat(vim.api.nvim_buf_get_lines(buf, 0, -1, false), "\n")
end

-- coroutine helpers ----------------------------------------------------
local main_co, main_fn -- the main loop coroutine and its body (defined below)
local function show_error(err)
  local msg = "cuckcoding: error, continuing: " .. san(err)
  dbg("ERROR " .. tostring(err))
  set_notice(msg)
  pcall(vim.api.nvim_echo, { { msg:sub(1, 200), "ErrorMsg" } }, false, {})
end
local function resume(co)
  local ok, err = coroutine.resume(co)
  if not ok then
    show_error(err)
    if co == main_co then -- the main loop died: say so (above) and start it again, the viewer keeps running
      main_co = coroutine.create(main_fn)
      vim.defer_fn(function() resume(main_co) end, 1000)
    end
  end
end
local function sleep(ms)
  local co = coroutine.running()
  vim.defer_fn(function() resume(co) end, math.max(1, math.floor(ms / SPEED)))
  coroutine.yield()
end

local function pos_to_rc(text, pos) -- pos: 1-based byte index -> 0-based row, byte col
  local prefix = text:sub(1, pos - 1)
  local _, nl = prefix:gsub("\n", "")
  local lastnl = prefix:match(".*()\n")
  local col = lastnl and (#prefix - lastnl) or #prefix
  return nl, col
end

local function set_cursor(row, col)
  pcall(vim.api.nvim_win_set_cursor, win, { row + 1, col })
end

-- split text into typing units: {str, instant}
local function units_of(s)
  local u, i, n = {}, 1, #s
  while i <= n do
    local c = s:sub(i, i)
    if c == " " or c == "\t" then
      local j = i
      while j < n and (s:sub(j + 1, j + 1) == " " or s:sub(j + 1, j + 1) == "\t") do j = j + 1 end
      if j > i then
        u[#u + 1] = { s:sub(i, j), true }
        i = j + 1
      else
        u[#u + 1] = { c, false }
        i = i + 1
      end
    elseif c == "\n" then
      u[#u + 1] = { "\n", false }
      i = i + 1
    else
      local b = c:byte()
      local len = (b >= 240 and 4) or (b >= 224 and 3) or (b >= 192 and 2) or 1
      u[#u + 1] = { s:sub(i, i + len - 1), false }
      i = i + len
    end
  end
  return u
end

-- human typing model ----------------------------------------------------
local ns_cur = vim.api.nvim_create_namespace("cuckcoding_cursor")
vim.api.nvim_set_hl(0, "LtCur", { bg = "#e0e0e0", fg = "#101010" })
vim.o.guicursor = "n-v-c-i:block-blinkon0"

local function show_cursor(row, col)
  vim.api.nvim_buf_clear_namespace(buf, ns_cur, 0, -1)
  local line = vim.api.nvim_buf_get_lines(buf, row, row + 1, false)[1] or ""
  if col < #line then
    local b = line:byte(col + 1)
    local len = (b >= 240 and 4) or (b >= 224 and 3) or (b >= 192 and 2) or 1
    pcall(vim.api.nvim_buf_set_extmark, buf, ns_cur, row, col, { end_col = math.min(#line, col + len), hl_group = "LtCur" })
  else
    pcall(vim.api.nvim_buf_set_extmark, buf, ns_cur, row, col, { virt_text = { { " ", "LtCur" } }, virt_text_pos = "overlay" })
  end
end

local function clear_cursor() vim.api.nvim_buf_clear_namespace(buf, ns_cur, 0, -1) end

local function randn() -- standard normal
  return math.sqrt(-2 * math.log(1 - math.random())) * math.cos(2 * math.pi * math.random())
end
local function rnd(a, b) return a + math.random() * (b - a) end

local FAST = {}
for w in ([[if end local return def the function then do for in and or not else elseif nil true false let const var fn is of to a an it as on at be]]):gmatch("%S+") do FAST[w] = true end

local KEYS = {}
do
  local rows = { "qwertyuiop", "asdfghjkl", "zxcvbnm" }
  for r, row in ipairs(rows) do
    for c = 1, #row do
      local nb = {}
      local function add(rr, cc)
        local rw = rows[rr]
        if rw and cc >= 1 and cc <= #rw and not (rr == r and cc == c) then nb[#nb + 1] = rw:sub(cc, cc) end
      end
      add(r, c - 1); add(r, c + 1); add(r - 1, c); add(r - 1, c + 1); add(r + 1, c - 1); add(r + 1, c)
      KEYS[row:sub(c, c)] = nb
    end
  end
end

-- build steps for text: { {s=str | del=true, d=delay_ms_before} }
local function build_steps(text, allow_typos)
  local steps = {}
  local n, i = #text, 1
  local pending = 0 -- delay carried to next visible char
  local bol = true -- at beginning of line (indent is instant)
  local fast_word = false
  local line_has_bs = false
  local function push(s, d) steps[#steps + 1] = { s = s, d = d } end
  while i <= n do
    local c = text:sub(i, i)
    if c == "\n" then
      push("\n", pending); pending = rnd(250, 600); bol = true
      local e = text:find("\n", i + 1, true) or (n + 1)
      line_has_bs = text:sub(i + 1, e - 1):find("\\", 1, true) ~= nil
      i = i + 1
    elseif (c == " " or c == "\t") and bol then
      local j = i
      while j < n and (text:sub(j + 1, j + 1) == " " or text:sub(j + 1, j + 1) == "\t") do j = j + 1 end
      push(text:sub(i, j), 0)
      i = j + 1
    else
      if i == 1 then
        local e = text:find("\n", 1, true) or (n + 1)
        line_has_bs = text:sub(1, e - 1):find("\\", 1, true) ~= nil
      end
      bol = false
      if c == " " or c == "\t" then
        push(c, pending); pending = rnd(60, 120)
        i = i + 1
      elseif c:match("[%w_]") then
        local w = text:match("^[%w_]+", i)
        local mult = FAST[w] and 0.65 or 1
        if pending == 0 and math.random() < 1 / 25 then pending = rnd(400, 900) end
        for k = 1, #w do
          local ch = w:sub(k, k)
          local d = (k == 1) and pending or math.exp(math.log(42) + 0.35 * randn()) * mult
          if k > 1 then d = math.min(130, math.max(25, d)) end
          pending = 0
          if allow_typos and not line_has_bs and ch:match("%a") and math.random() < 1 / 60 and KEYS[ch:lower()] then
            local nb = KEYS[ch:lower()]
            local wrong = nb[math.random(#nb)]
            if ch:match("%u") then wrong = wrong:upper() end
            push(wrong, d)
            steps[#steps + 1] = { del = true, d = rnd(150, 300) }
            push(ch, rnd(40, 90))
          else
            push(ch, d)
          end
        end
        i = i + #w
      else
        local b = c:byte()
        local len = (b >= 240 and 4) or (b >= 224 and 3) or (b >= 192 and 2) or 1
        local ch = text:sub(i, i + len - 1)
        local d = pending
        if ch:match("^[%(%[{=]$") then d = d + rnd(40, 120) end
        if d == 0 then d = math.max(25, math.min(130, math.exp(math.log(55) + 0.3 * randn()))) end
        push(ch, d)
        pending = 0
        if ch:match("^[,;:%.%)%]}]$") then pending = rnd(120, 250) end
        i = i + len
      end
    end
  end
  return steps
end

-- type `text` at (row,col); returns end row,col. cap = max seconds for the human part.
local function type_text(text, row, col, cap)
  local fast = #queue > 10
  local scale = 1
  local rest = nil
  if #queue > 5 then scale = 0.5 end
  if #text > 3000 then
    -- first ~400 chars human (cut at a line end), the rest line by line
    local cut = text:find("\n", 400, true) or #text
    rest = text:sub(cut + 1)
    text = text:sub(1, cut)
    cap = math.min(cap, 8)
  end
  local steps = (fast and {}) or build_steps(text, true)
  if fast then rest = (rest and (text .. rest)) or text; text = "" end
  local total = 0
  for _, st in ipairs(steps) do total = total + st.d end
  if total * scale > cap * 1000 then scale = cap * 1000 / total end
  if scale < 0.3 then -- fast-forward: drop typo corrections
    local ns2 = {}
    for _, st in ipairs(steps) do ns2[#ns2 + 1] = st end
    steps = {}
    local k = 1
    while k <= #ns2 do
      local st = ns2[k]
      if ns2[k + 1] and ns2[k + 1].del then k = k + 2 -- skip wrong char + delete
      else steps[#steps + 1] = st; k = k + 1 end
    end
  end
  local deadline = uv.hrtime() + (cap + 2) * 1e9
  local acc = 0
  local cue
  local function ins(s)
    local parts = vim.split(s, "\n", { plain = true })
    vim.api.nvim_buf_set_text(buf, row, col, row, col, parts)
    if #parts > 1 then row = row + #parts - 1; col = #parts[#parts] else col = col + #s end
  end
  for _, st in ipairs(steps) do
    acc = acc + st.d * scale
    if uv.hrtime() > deadline then acc = 0 end
    if acc >= 4 then
      set_cursor(row, col); show_cursor(row, col)
      if cue then click(cue); cue = nil end
      sleep(acc); acc = 0
    end
    if st.del then
      if col > 0 then
        vim.api.nvim_buf_set_text(buf, row, col - 1, row, col, { "" })
        col = col - 1
      end
    else
      ins(st.s)
    end
    set_cursor(row, col)
    if scale < 0.3 then cue = "bulk"
    elseif st.del then cue = "backspace"
    elseif st.s == "\n" then cue = "return"
    elseif st.s == " " or st.s == "\t" then cue = "space"
    elseif not st.s:match("^%s+$") then cue = "key" end
  end
  if cue then click(cue) end
  if rest and rest ~= "" then
    local lines = {}
    for line in (rest .. "\n"):gmatch("(.-)\n") do lines[#lines + 1] = line end
    local per = math.min(40, 4000 / math.max(1, #lines))
    if fast then per = math.min(per, 15) end
    for k = 1, #lines do
      local s = lines[k] .. ((k < #lines) and "\n" or "")
      ins(s)
      set_cursor(row, col); show_cursor(row, col)
      if s:find("%S") then click("bulk") end
      sleep(per)
    end
  end
  show_cursor(row, col)
  return row, col
end

local function find_plain(h, n, init)
  return h:find(n, init or 1, true)
end

local function replace_first(h, a, b)
  local s, e = find_plain(h, a)
  if not s then return nil end
  return h:sub(1, s - 1) .. b .. h:sub(e + 1), s
end

local function replace_all_plain(h, a, b)
  local out, i = {}, 1
  while true do
    local s, e = find_plain(h, a, i)
    if not s then break end
    out[#out + 1] = h:sub(i, s - 1); out[#out + 1] = b
    i = e + 1
  end
  out[#out + 1] = h:sub(i)
  return table.concat(out)
end

local function cap_for(base)
  local c = base
  if #queue > 10 then c = math.min(c, 2) end
  return c
end

-- event handlers -------------------------------------------------------
local function do_write(ev)
  show_text("", ev.file)
  sleep(300)
  local text = lf(ev.content or "")
  type_text(text, 0, 0, cap_for(12))
  clear_cursor()
  dbg(string.format("done Write %s equal=%s", ev.file, tostring(buf_text() == text)))
end

local function do_edit(ev)
  local old, new = lf(ev.old or ""), lf(ev.new or "")
  local disk = type(ev.after) == "string" and lf(ev.after) or read_file(ev.file)
  if not disk then dbg("skip Edit (no file) " .. tostring(ev.file)); return end
  local before, pos, mode
  if new ~= "" and not ev.replace_all and find_plain(disk, new) and old ~= "" then
    before, pos = replace_first(disk, new, old)
    mode = "reconstruct"
  elseif old ~= "" and find_plain(disk, old) then
    before, pos = disk, (find_plain(disk, old))
    mode = "ondisk-old"
  elseif old ~= "" and shown_file == ev.file and find_plain(buf_text(), old) then
    -- The file was rewritten later: build on what is on screen.
    before = buf_text()
    pos = (find_plain(before, old))
    mode = "onscreen-old"
  end
  if not before then
    show_text(disk, ev.file)
    -- flash new lines if located
    local s = new ~= "" and find_plain(disk, new)
    if s then
      local r1, c1 = pos_to_rc(disk, s)
      local r2, c2 = pos_to_rc(disk, s + #new)
      set_cursor(r1, c1)
      pcall(vim.api.nvim_buf_set_extmark, buf, ns, r1, c1, { end_row = r2, end_col = c2, hl_group = "LtNew" })
      sleep(900)
      vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
    end
    dbg("done Edit(flash) " .. ev.file)
    return
  end
  show_text(before, ev.file)
  local r, c = pos_to_rc(before, pos)
  set_cursor(r, c)
  show_cursor(r, c)
  sleep(rnd(500, 900) * (#queue > 5 and 0.5 or 1))
  -- replace_all: other occurrences are not animated; only the located one, rest stay as in the final file
  local r2, c2 = pos_to_rc(before, pos + #old)
  pcall(vim.api.nvim_buf_set_extmark, buf, ns, r, c, { end_row = r2, end_col = c2, hl_group = "LtDel" })
  sleep(300)
  vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
  vim.api.nvim_buf_set_text(buf, r, c, r2, c2, { "" })
  set_cursor(r, c)
  show_cursor(r, c)
  if old ~= "" then click("backspace") end
  sleep(80)
  type_text(new, r, c, cap_for(12))
  clear_cursor()
  if ev.replace_all and mode == "reconstruct" then
    -- bring remaining occurrences to final state instantly
    local final = read_file(ev.file)
    if final and buf_text() ~= final then show_text(final, ev.file) end
  end
  dbg(string.format("done Edit(%s) %s equal=%s", mode, ev.file, tostring(buf_text() == disk)))
end

-- quiet activity: one compact line, no typing, no sound; never touches a file that is being typed
local function render_log()
  local h = math.max(1, vim.api.nvim_win_get_height(win))
  local w = math.max(10, vim.api.nvim_win_get_width(win))
  local first = math.max(1, #act_log - h + 1)
  local lines = {}
  for i = first, #act_log do
    local l = act_log[i]
    if vim.fn.strdisplaywidth(l) > w - 1 then l = vim.fn.strcharpart(l, 0, w - 2) .. "…" end
    lines[#lines + 1] = l
  end
  showing_idle, showing_log, showing_term, shown_file = false, true, false, nil
  vim.wo[win].number = false
  vim.wo[win].cursorline = false
  vim.bo[buf].filetype = ""
  vim.bo[buf].syntax = "off"
  set_lines(lines)
  vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
  clear_cursor()
  for i = 1, #lines do vim.api.nvim_buf_add_highlight(buf, ns, "LtIdle", i - 1, 0, -1) end
end

local function activity(ev)
  last_activity = uv.hrtime()
  idle_msg = DEFAULT_IDLE
  local line = san(string.format("%s  %s  %s  %s", os.date("%H:%M:%S", math.floor(tonumber(ev.ts) or os.time())),
    tostring(ev.agent or "?"), tostring(ev.tool or "?"), tostring(ev.summary or "")))
  act_log[#act_log + 1] = line
  if #act_log > 200 then table.remove(act_log, 1) end
  last_act = san(string.format("%s %s %s", tostring(ev.agent or "?"), tostring(ev.tool or "?"), tostring(ev.summary or "")))
  last_act_t = uv.hrtime()
  if showing_idle or showing_log then
    render_log()
    cur = { agent = "", file = "", tool = "" }
  end
  processed = processed + 1
  winbar()
end

-- terminal scene: a shell command acted out (prompt, the command typed, "running", output, status line) ------
-- After the command is typed the scene waits for its end record. It stops waiting after TERM_WAIT_MAX seconds,
-- or after TERM_WAIT_BUSY seconds once something else is queued behind it (a long-running command never blocks
-- the queue). Both count viewer time (scaled by CUCKCODING_SPEED like every pause). The output of a scene that
-- was left like that, or whose start was never seen, is shown later, in queue order, as a compact block.
local TERM_WAIT_MAX, TERM_WAIT_BUSY, TERM_POLL_MS = 120, 3, 150
local TERM_BLOCK_LINES, TERM_TYPE_CAP, TERM_REMEMBER = 12, 8, 500
local TERM_ON = (function()
  local v = (os.getenv("CUCKCODING_NO_TERMINAL") or "0"):lower():gsub("^%s+", ""):gsub("%s+$", "")
  return v == "" or v == "0" or v == "false" or v == "no" or v == "off"
end)()
local term_open = {} -- start id -> true: scenes queued or playing, their end record is expected
local term_ends = {} -- start id -> end record that arrived for one of those
local term_late = {} -- start id -> command: scenes we stopped waiting for (their end comes as a block)
local term_skip = {} -- start id -> true: scenes shown as one line (skip-ahead): so is their end
local term_done = {} -- start id -> true: the end was already shown (a start arriving now is one line)
local MORE_PAT = "^\226\128\166 %d+ more lines? \226\128\166$"

local mem_n = setmetatable({}, { __mode = "k" })
local function remember(t, k, v)
  if t[k] == nil then mem_n[t] = (mem_n[t] or 0) + 1 end
  if mem_n[t] > TERM_REMEMBER then
    for key in pairs(t) do t[key] = nil end
    mem_n[t] = 1
  end
  t[k] = v
end

-- text of a scene: LF only (never a ^M on screen), every other control character visible
local function term_clean(s)
  s = lf(type(s) == "string" and s or "")
  return (s:gsub("[%z\1-\8\11-\31\127]", function(c) return string.format("\\x%02x", c:byte()) end))
end

local function term_prompt(ev)
  local cwd = type(ev.cwd) == "string" and ev.cwd or ""
  local name = san(cwd:gsub("\\", "/"):gsub("/+$", ""):match("([^/]+)$") or "")
  if vim.fn.strchars(name) > 24 then name = vim.fn.strcharpart(name, 0, 23) .. "…" end
  return (name ~= "" and (name .. " ") or "") .. (ev.shell == "powershell" and "PS> " or "$ ")
end

local function term_status_text(e)
  local s
  if e.interrupted == true then s = "interrupted"
  elseif e.background == true then s = "running in background"
  elseif type(e.exit) == "number" then s = string.format("exit %d", e.exit)
  elseif e.failed == true then s = "failed"
  else s = "ok" end
  local ms = e.ms
  if type(ms) == "number" and ms >= 0 then
    if ms < 60000 then s = s .. string.format(" (%.1fs)", ms / 1000)
    else s = s .. string.format(" (%dm%02ds)", math.floor(ms / 60000), math.floor(ms / 1000) % 60) end
  end
  return s
end

local function term_screen()
  showing_idle, showing_log, showing_term, shown_file = false, false, true, nil
  vim.wo[win].number = false
  vim.wo[win].cursorline = false
  vim.bo[buf].filetype = ""
  vim.bo[buf].syntax = "off"
  set_lines({ "" })
  vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
  clear_cursor()
end

local function term_end_pos()
  local n = vim.api.nvim_buf_line_count(buf)
  local l = vim.api.nvim_buf_get_lines(buf, n - 1, n, false)[1] or ""
  return n - 1, #l
end

-- append text (may hold newlines) at the end of the scene; the view follows the end
local function term_add(s, hl)
  local r, c = term_end_pos()
  local parts = vim.split(s, "\n", { plain = true })
  vim.api.nvim_buf_set_text(buf, r, c, r, c, parts)
  if hl then
    for i, part in ipairs(parts) do
      local c0 = (i == 1) and c or 0
      if part ~= "" then
        pcall(vim.api.nvim_buf_set_extmark, buf, ns, r + i - 1, c0, { end_col = c0 + #part, hl_group = hl })
      end
    end
  end
  local r2, c2 = term_end_pos()
  set_cursor(r2, c2)
end

local function term_lines(out)
  out = term_clean(out):gsub("\t", "    ")
  if out == "" then return {} end
  return vim.split(out, "\n", { plain = true })
end

local function term_status(e)
  local hl = "LtOk"
  if e.interrupted == true or e.background == true then hl = "LtWarn"
  elseif e.failed == true or (type(e.exit) == "number" and e.exit ~= 0) then hl = "LtFail" end
  term_add("[" .. term_status_text(e) .. "]", hl)
end

-- "running" until the scene's end record is here -> that record, or nil when we stop waiting
local function term_wait(rid)
  local row = vim.api.nvim_buf_line_count(buf) - 1
  local waited, k = 0, 0
  local function line(text)
    vim.api.nvim_buf_set_lines(buf, row, row + 1, false, { text })
    vim.api.nvim_buf_clear_namespace(buf, ns, row, row + 1)
    if text ~= "" then pcall(vim.api.nvim_buf_set_extmark, buf, ns, row, 0, { end_col = #text, hl_group = "LtDim" }) end
    set_cursor(row, #text)
  end
  while true do
    local e = term_ends[rid]
    if e and k > 0 then
      term_ends[rid] = nil
      line("")
      return e
    end
    if not e and k > 0 and (waited > TERM_WAIT_MAX * 1000 or (waited > TERM_WAIT_BUSY * 1000 and #queue > 0)) then
      line("")
      return nil
    end
    line("running" .. string.rep(".", k % 4))
    if e then sleep(250) -- already here (replay, a fast command): still one beat of "running"
    else sleep(TERM_POLL_MS); waited = waited + TERM_POLL_MS end
    k = k + 1
  end
end

local function do_terminal(ev)
  local rid = ev.id
  local prompt = term_prompt(ev)
  local cmd = term_clean(ev.command)
  term_screen()
  set_lines({ prompt })
  local plen = #(prompt:gsub("%s+$", ""))
  pcall(vim.api.nvim_buf_set_extmark, buf, ns, 0, 0, { end_col = plen, hl_group = "LtPrompt" })
  set_cursor(0, #prompt)
  show_cursor(0, #prompt)
  sleep(300)
  type_text(cmd, 0, #prompt, (#queue > 10) and 2 or TERM_TYPE_CAP)
  clear_cursor()
  term_add("\n")
  local e = term_wait(rid)
  term_open[rid] = nil
  if not e then
    remember(term_late, rid, cmd:match("^[^\n]*") or "")
    term_add("[still running: its output is shown when it ends]", "LtDim")
    dbg("terminal: stopped waiting for " .. tostring(rid))
    sleep(400)
    return
  end
  remember(term_done, rid, true)
  local lines = term_lines(e.output)
  local per = math.min(40, 1200 / math.max(1, #lines))
  for _, l in ipairs(lines) do
    term_add(l .. "\n", l:match(MORE_PAT) and "LtDim" or nil) -- printed, not typed: no sound
    sleep(per)
  end
  term_status(e)
  dbg("done terminal " .. tostring(rid))
  sleep(500)
end

-- an end record without a scene to finish (we stopped waiting for it, or its start was never seen):
-- its output at once as a short block, below the scene on screen if there is one
local function do_term_block(ev)
  local cmd = term_late[ev.ref] or ""
  term_late[ev.ref] = nil
  local lines = term_lines(ev.output)
  if #lines > TERM_BLOCK_LINES then
    local short = {}
    for i = 1, 8 do short[#short + 1] = lines[i] end
    short[#short + 1] = "… " .. (#lines - 11) .. " more lines …"
    for i = #lines - 2, #lines do short[#short + 1] = lines[i] end
    lines = short
  end
  if not showing_term then
    term_screen()
  else
    local _, c = term_end_pos()
    term_add(c > 0 and "\n\n" or "\n")
  end
  local title = cmd ~= "" and ("output of: " .. cmd)
    or ("output of an earlier " .. (ev.shell == "powershell" and "PowerShell" or "shell") .. " command")
  term_add(title .. "\n", "LtDim")
  for _, l in ipairs(lines) do term_add(l .. "\n", l:match(MORE_PAT) and "LtDim" or nil) end
  term_status(ev)
  dbg("done terminal block " .. tostring(ev.ref))
  sleep(600)
end

-- route a terminal record read from the events file: "queued", "kept" (stored or dropped) or "line"
-- (show it as the one-line activity it also is)
local function feed_terminal(ev)
  if ev.phase == "start" then
    local rid = ev.id
    if not TERM_ON or type(rid) ~= "string" or rid == "" or type(ev.command) ~= "string"
      or term_done[rid] or term_open[rid] then return "line" end
    term_open[rid] = true
    queue[#queue + 1] = ev
    dbg("queued terminal " .. rid)
    return "queued"
  end
  if ev.phase ~= "end" then return "line" end
  if not TERM_ON then return "kept" end -- scenes are off: the start's one line is all there is, as before
  local ref = ev.ref
  if type(ref) ~= "string" or ref == "" or type(ev.output) ~= "string" then return "line" end
  if term_skip[ref] then term_skip[ref] = nil; return "line" end
  if term_open[ref] then term_ends[ref] = ev; return "kept" end
  if term_done[ref] then return "kept" end -- a duplicate
  remember(term_done, ref, true)
  queue[#queue + 1] = ev -- late, or its start was never seen: a compact block
  return "queued"
end

-- long queue: a queued scene (or block) becomes the one-line activity it also is
local function term_degrade(ev)
  if ev.phase == "start" then
    local e = term_ends[ev.id]
    term_open[ev.id], term_ends[ev.id] = nil, nil
    activity(ev)
    if e then activity(e) else remember(term_skip, ev.id, true) end
  else
    activity(ev)
  end
end

-- long queue: skip ahead. Edits of one file collapse to a single silent "show the final state" step.
-- Terminal scenes are not typed then: each becomes one activity line.
local SKIP_OVER, QUEUE_CAP, skipped_total = 30, 200, 0
local function skip_ahead()
  local counts, seen, out, skipped = {}, {}, {}, 0
  local edits = {}
  for _, ev in ipairs(queue) do
    if ev.scene == "terminal" then term_degrade(ev) else edits[#edits + 1] = ev end
  end
  queue = edits
  for _, ev in ipairs(queue) do counts[ev.file] = (counts[ev.file] or 0) + 1 end
  for _, ev in ipairs(queue) do
    seen[ev.file] = (seen[ev.file] or 0) + 1
    if seen[ev.file] < counts[ev.file] then skipped = skipped + 1
    elseif counts[ev.file] > 1 then
      local j = {}
      for k, v in pairs(ev) do j[k] = v end
      j.tool, j.quiet = "Jump", true
      out[#out + 1] = j
    else out[#out + 1] = ev end
  end
  while #out > QUEUE_CAP do table.remove(out, 1); skipped = skipped + 1 end
  queue = out
  if skipped > 0 then
    skipped_total = skipped_total + skipped
    set_notice("skipped " .. skipped_total)
    dbg("skipped " .. skipped_total)
  end
end

local function do_jump(ev)
  local text = read_file(ev.file)
  if not text then return end
  show_text(text, ev.file)
  sleep(300)
end

local function process_terminal(ev)
  silent_now = ev.quiet ~= false -- the existing rule: quiet records make no sound
  last_activity = uv.hrtime()
  idle_msg = DEFAULT_IDLE
  cur = { agent = tostring(ev.agent or "?"), file = "terminal", tool = tostring(ev.tool or "") }
  winbar()
  local ok, err = pcall(function()
    if ev.phase == "start" then do_terminal(ev) else do_term_block(ev) end
  end)
  silent_now = false
  if ev.phase == "start" then term_open[ev.id] = nil end
  if not ok then dbg("ERROR terminal " .. tostring(err)) end
  last_activity = uv.hrtime()
  processed = processed + 1
end

local function process(ev)
  if ev.scene == "terminal" and ev.kind == "activity" then return process_terminal(ev) end
  local src = tostring(ev.source or "")
  -- sound only for a real, non-quiet edit; never for quiet / shell-derived / git-derived / skipped ones
  silent_now = not (ev.kind == "edit" and not ev.quiet) or src:find("bash", 1, true) ~= nil or src == "git"
  last_activity = uv.hrtime()
  idle_msg = DEFAULT_IDLE
  cur = { agent = tostring(ev.agent or "?"), file = tostring(ev.file or ""), tool = tostring(ev.tool or "") }
  winbar()
  local ok, err = pcall(function()
    if ev.tool == "Jump" then do_jump(ev)
    elseif ev.tool == "Write" then do_write(ev)
    elseif ev.tool == "NotebookEdit" then do_write({ file = ev.file, content = ev.new_source or "" })
    else do_edit(ev) end
  end)
  silent_now = false
  if not ok then dbg("ERROR process " .. tostring(err)) end
  last_activity = uv.hrtime()
  processed = processed + 1
end

-- main loop coroutine ----------------------------------------------------
local faulted = false
main_fn = function()
  while true do
    if os.getenv("CUCKCODING_DEBUG_FAULT") and not faulted and #queue > 0 then -- test hook: kill the loop once
      faulted = true
      error("injected fault")
    end
    if #queue > SKIP_OVER then skip_ahead() end
    if #queue > 0 then
      local ev = table.remove(queue, 1)
      process(ev)
      winbar()
      sleep(#queue > 10 and 150 or 600)
    else
      if DUMP and processed > 0 then -- test mode: write the buffer out and quit
        local f = io.open(DUMP, "wb")
        if f then f:write(buf_text()); f:close() end
        vim.cmd("qa!")
      end
      if not showing_idle and (uv.hrtime() - last_activity) > 8e9 then idle_screen() end
      sleep(100)
    end
  end
end
main_co = coroutine.create(main_fn)

-- poller -----------------------------------------------------------------
local offset = 0
local partial = ""

local function push_line(line)
  if line == "" then return end
  local ok, ev = pcall(vim.json.decode, line)
  if ok and type(ev) == "table" then
    if not REPLAY_CUTOFF or (tonumber(ev.ts) or 0) >= REPLAY_CUTOFF then
      if ev.kind == "activity" then
        if type(ev.tool) == "string" and ev.tool ~= "" then
          local how = "line"
          if ev.scene == "terminal" then how = feed_terminal(ev) end
          if how == "line" then activity(ev) end
        end
      elseif type(ev.file) == "string" and ev.file ~= "" and type(ev.tool) == "string" then
        queue[#queue + 1] = ev
        dbg("queued " .. tostring(ev.tool) .. " " .. tostring(ev.file))
      end
    end
  end
end

local function poll()
  local st = uv.fs_stat(EVENTS)
  if not st then offset = 0; return end
  if st.size < offset then offset = 0; partial = "" end -- rotated
  if st.size == offset then return end
  local fd = uv.fs_open(EVENTS, "r", 438)
  if not fd then return end
  local data = uv.fs_read(fd, st.size - offset, offset)
  uv.fs_close(fd)
  if not data then return end
  offset = offset + #data
  data = partial .. data
  local lines = vim.split(data, "\n", { plain = true })
  partial = table.remove(lines)
  for _, l in ipairs(lines) do push_line(l) end
  winbar()
end

REPLAY_CUTOFF = nil
local st0 = uv.fs_stat(EVENTS)
if REPLAY then
  REPLAY_CUTOFF = os.time() - REPLAY * 60
  offset = 0
  -- do not apply a multi-MB backlog blindly: poll() filters by ts
else
  offset = st0 and st0.size or 0
end

idle_screen()
winbar()
local timer = uv.new_timer()
timer:start(50, 200, vim.schedule_wrap(function()
  local ok, err = pcall(poll)
  if not ok then dbg("ERROR poll " .. tostring(err)) end
  if notice ~= "" then pcall(winbar) end -- lets a notice expire
end))
vim.schedule(function() resume(main_co) end)
dbg("started events=" .. EVENTS .. " offset=" .. offset)
