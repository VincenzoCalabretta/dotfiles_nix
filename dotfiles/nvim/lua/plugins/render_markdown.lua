-- modules/nvim.nix writes the nixpkgs plugin path here.
local function plugin_path()
	local config_home = vim.env.XDG_CONFIG_HOME or (vim.env.HOME .. "/.config")
	local path = config_home .. "/render-markdown-nvim/plugin-path"
	if vim.fn.filereadable(path) == 1 then
		return vim.trim(vim.fn.readfile(path)[1] or "")
	end
end

return {
	{
		"MeanderingProgrammer/render-markdown.nvim",
		dir = plugin_path(),
		name = "render-markdown.nvim",
		ft = "markdown",
		-- At startup, so it is in place before any Markdown is highlighted.
		init = function()
			require("render_markdown_literal").setup()
		end,
		opts = {
			-- Stay rendered in insert mode too; only the cursor line shows raw.
			render_modes = true,
			-- Colors are in plugins/colorscheme.lua.
			heading = { backgrounds = {} },
		},
		config = function(_, opts)
			-- Hide the column-80 stripe while a buffer is rendered.
			opts.win_options = { colorcolumn = { default = vim.o.colorcolumn, rendered = "" } }
			require("render-markdown").setup(opts)
			require("render_markdown_br").setup()
		end,
	},
}
