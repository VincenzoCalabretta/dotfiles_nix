-- Renders a real table with the nixpkgs plugin, so this fails when a plugin
-- update moves the internals that render_markdown_br patches.
-- Run with `nvim -l`: unlike `+luafile ... +qa`, it exits 1 on a failed assert.
vim.opt.runtimepath:prepend(assert(vim.env.RENDER_MARKDOWN_PATH))
vim.opt.runtimepath:prepend(assert(vim.env.NVIM_CONFIG_DIR))
vim.o.columns = 80
vim.cmd("filetype plugin on")
vim.cmd("runtime plugin/render-markdown.lua")
require("render-markdown").setup({ render_modes = true, debounce = 0 })
require("render_markdown_br").setup()

local file = vim.fn.tempname() .. ".md"
vim.fn.writefile({ "Intro.", "", "| Name | Note |", "| --- | --- |", "| a | one<br>two<br />three |" }, file)
vim.cmd.edit(file)

local ns = vim.api.nvim_create_namespace("render-markdown.nvim")
local rendered = {}
vim.wait(5000, function()
	rendered = {}
	for _, mark in ipairs(vim.api.nvim_buf_get_extmarks(0, ns, 0, -1, { details = true })) do
		for _, line in ipairs(mark[4].virt_lines or {}) do
			local parts = vim.tbl_map(function(chunk)
				return chunk[1]
			end, line)
			rendered[#rendered + 1] = table.concat(parts)
		end
	end
	return #rendered >= 3
end, 10)

local screen = table.concat(rendered, "\n")
for _, pattern in ipairs({ "│ a +│ one ", "│ +│ two ", "│ +│ three " }) do
	assert(screen:find(pattern), "missing " .. pattern .. " in:\n" .. screen)
end
assert(not screen:find("<br", 1, true), "literal <br> left in:\n" .. screen)
