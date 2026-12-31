-- render-markdown.nvim hides Markdown markup, and Neovim's inline parser sees
-- markup where there is none: any [...] is a link to it, and "_" inside a word
-- can start italics. So "CTR_EL0[29]" showed as "CTR_EL029" and "PART_1" as
-- "PART1". This edits the highlight query that says what to hide; the plugin
-- reads the same query. Covered by the render-markdown-literal flake check.
local M = {}

-- True for "_" emphasis, or one of its marks, that touches a word. Real Markdown
-- treats that as plain text.
local function inside_word(match, _, source, predicate)
	for _, node in ipairs(match[predicate[2]] or {}) do
		local span = node:type() == "emphasis_delimiter" and node:parent() or node
		local srow, scol, sbyte = span:start()
		local erow, ecol, ebyte = span:end_()
		local before, after
		if type(source) == "string" then
			before, after = source:sub(sbyte, sbyte), source:sub(ebyte + 1, ebyte + 1)
		else
			before = vim.api.nvim_buf_get_text(source, srow, math.max(scol - 1, 0), srow, scol, {})[1]
			after = vim.api.nvim_buf_get_text(source, erow, ecol, erow, -1, {})[1]:sub(1, 1)
		end
		local mark = vim.treesitter.get_node_text(span, source):sub(1, 1)
		if mark == "_" and (before:match("%w") or after:match("%w")) then
			return true
		end
	end
	return false
end

-- { Lua pattern matching a rule of the query, its replacement }
local edits = {
	-- [...]: hide the brackets of [!NOTE] and [^1] only, which the plugin draws over.
	{
		'%(shortcut_link%s*%[%s*"%["%s*"%]"%s*%]%s*@markup%.link%s*%(#set! conceal ""%)%)',
		'((shortcut_link ["[" "]"] @markup.link) @_whole (#lua-match? @_whole "^%[[!^]")'
			.. ' (#set! @markup.link conceal ""))',
	},
	-- [a][b] and [a][]: hide nothing, or the second pair vanishes with its content.
	{
		'%(full_reference_link%s*%[%s*"%["%s*"%]"%s*%(link_label%)%s*%]%s*@markup%.link%s*%(#set! conceal ""%)%)',
		"",
	},
	{ '%(collapsed_reference_link%s*%[%s*"%["%s*"%]"%s*%]%s*@markup%.link%s*%(#set! conceal ""%)%)', "" },
	-- Emphasis marks: hide them, and style the text, only when it really is emphasis.
	{
		'%(%[%s*%(code_span_delimiter%)%s*%(emphasis_delimiter%)%s*%]%s*@conceal%s*%(#set! conceal ""%)%)',
		'((code_span_delimiter) @conceal (#set! conceal ""))\n'
			.. '((emphasis_delimiter) @conceal (#not-md-inside-word? @conceal) (#set! conceal ""))',
	},
	{ "%(emphasis%) @markup%.italic", "((emphasis) @markup.italic (#not-md-inside-word? @markup.italic))" },
	{
		"%(strong_emphasis%) @markup%.strong",
		"((strong_emphasis) @markup.strong (#not-md-inside-word? @markup.strong))",
	},
}

function M.setup()
	vim.treesitter.query.add_predicate("md-inside-word?", inside_word, { force = true })

	local files = vim.treesitter.query.get_files("markdown_inline", "highlights")
	local query = table.concat(
		vim.tbl_map(function(file)
			return table.concat(vim.fn.readfile(file), "\n")
		end, files),
		"\n"
	)

	for i, edit in ipairs(edits) do
		local count
		query, count = query:gsub(edit[1], function()
			return edit[2]
		end)
		if count == 0 then
			vim.notify(("render_markdown_literal: rule %d no longer matches"):format(i), vim.log.levels.WARN)
		end
	end

	vim.treesitter.query.set("markdown_inline", "highlights", query)
end

return M
