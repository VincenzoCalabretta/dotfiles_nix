-- Fails when a query update stops render_markdown_literal from matching, so that
-- brackets or underscores in register names would be hidden again.
-- Run with `nvim -l`: unlike `+luafile ... +qa`, it exits 1 on a failed assert.
vim.opt.runtimepath:prepend(assert(vim.env.NVIM_CONFIG_DIR))

local warnings = {}
vim.notify = function(message)
	warnings[#warnings + 1] = message
end
require("render_markdown_literal").setup()
assert(#warnings == 0, table.concat(warnings, "\n"))

local buf = vim.api.nvim_create_buf(false, true)

-- What is left of a line of Markdown once the hidden characters are gone.
local function shown(line)
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, { line })
	local parser = assert(vim.treesitter.get_parser(buf, "markdown"))
	parser:parse(true)
	local query = assert(vim.treesitter.query.get("markdown_inline", "highlights"))
	local hidden = {}
	parser:for_each_tree(function(tree, language_tree)
		if language_tree:lang() ~= "markdown_inline" then
			return
		end
		for id, node, metadata in query:iter_captures(tree:root(), buf) do
			if metadata.conceal or (metadata[id] and metadata[id].conceal) then
				local _, first, _, last = node:range()
				for column = first + 1, last do
					hidden[column] = true
				end
			end
		end
	end)
	local kept = {}
	for column = 1, #line do
		if not hidden[column] then
			kept[#kept + 1] = line:sub(column, column)
		end
	end
	return table.concat(kept)
end

local cases = {
	-- text that must stay as written
	["Bits [63:27] of CTR_EL0[29]."] = "Bits [63:27] of CTR_EL0[29].",
	["P[n][7:0] and [x][]"] = "P[n][7:0] and [x][]",
	["DES_0<br>PART_1"] = "DES_0<br>PART_1",
	["TRCPIDR1.DES_0 and ext-TRCPIDR2.DES_1"] = "TRCPIDR1.DES_0 and ext-TRCPIDR2.DES_1",
	-- markup that must still be hidden
	["_italic_, **bold**, `code` and [a link](a.md)"] = "italic, bold, code and a link",
	["> [!NOTE]"] = "> !NOTE",
	["A footnote[^1]."] = "A footnote^1.",
}
for line, expected in pairs(cases) do
	local got = shown(line)
	assert(got == expected, ("%q shows as %q, want %q"):format(line, got, expected))
end
