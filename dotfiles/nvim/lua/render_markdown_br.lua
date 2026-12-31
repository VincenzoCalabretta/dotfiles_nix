-- render-markdown.nvim wraps wide tables but prints <br> literally. This turns
-- each <br> inside a table cell into a line break.
--
-- It patches two plugin internals, covered by the render-markdown-br flake
-- check. If they move, tables still render and <br> shows as text.
local M = {}

local function split_wrap(wrap)
	return function(units, width)
		local out, segment = {}, {}
		local function flush()
			vim.list_extend(out, wrap(segment, width))
			segment = {}
		end
		local i = 1
		while i <= #units do
			-- One unit is one character; "<br />" is the longest tag matched.
			local head = {}
			for j = i, math.min(i + 5, #units) do
				head[#head + 1] = units[j].text
			end
			local tag = table.concat(head):match("^<[Bb][Rr] ?/?>")
			if tag then
				flush()
				i = i + #tag
			else
				segment[#segment + 1] = units[i]
				i = i + 1
			end
		end
		flush()
		return out
	end
end

function M.setup()
	local has_parser, parser = pcall(require, "render-markdown.parser.table")
	local has_table, renderer = pcall(require, "render-markdown.render.markdown.table")
	if not (has_parser and has_table and parser.wrap and renderer.row_fits) then
		vim.notify("render-markdown internals changed: <br> shows as text", vim.log.levels.WARN)
		return
	end

	parser.wrap = split_wrap(parser.wrap)

	-- Short rows containing <br> must take the wrapping path too.
	local row_fits = renderer.row_fits
	renderer.row_fits = function(self, row)
		return not row.node.text:find("<[Bb][Rr] ?/?>") and row_fits(self, row)
	end
end

return M
