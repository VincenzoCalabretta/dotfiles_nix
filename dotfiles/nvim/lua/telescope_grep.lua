local M = {}

local function grep(picker, opts)
  -- libuv returns nil if the working directory was removed while Nvim was open.
  -- Telescope passes that nil to path_expand(), which raises a Lua error.
  local cwd = vim.uv.cwd()
  if not cwd then
    vim.notify(
      'Cannot search: Neovim\'s working directory is unavailable. Run :cd /path/to/your/project, then retry.',
      vim.log.levels.WARN
    )
    return
  end

  opts = vim.tbl_extend('force', { cwd = cwd }, opts or {})
  return require('telescope.builtin')[picker](opts)
end

function M.live_grep(opts)
  return grep('live_grep', opts)
end

function M.grep_string(opts)
  return grep('grep_string', opts)
end

return M
