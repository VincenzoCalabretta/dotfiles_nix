return {
  {
    "folke/tokyonight.nvim",
    priority = 1000, -- load before other UI plugins so they see the right highlights
    opts = {
      style = "night", -- also: "storm", "moon", "day" (light)
      transparent = false,
      styles = {
        comments = { italic = true },
        keywords = { italic = true },
      },
      -- Plain Markdown: grey lines and markers, bold headings, no accent colors.
      on_highlights = function(hl, c)
        local muted = { fg = c.dark3 }
        local heading = { fg = c.fg, bold = true }
        for level = 1, 6 do
          hl["@markup.heading." .. level .. ".markdown"] = heading
          hl["RenderMarkdownH" .. level .. "Fg"] = muted -- icons and signs
        end
        hl["@markup.heading.markdown"] = heading -- table header cells
        hl["@markup.link.label.markdown_inline"] = { fg = c.fg }
        hl["@markup.raw.markdown_inline"] = { bg = c.bg_highlight }
        hl["@markup.raw.block.markdown"] = { fg = c.fg_dark }
        hl.RenderMarkdownTableHead = muted
        hl.RenderMarkdownTableRow = muted
        hl.RenderMarkdownBullet = muted
        hl.RenderMarkdownDash = muted
        hl.RenderMarkdownLink = muted
      end,
    },
    config = function(_, opts)
      require("tokyonight").setup(opts)
      vim.cmd.colorscheme("tokyonight")
    end,
  },
}
