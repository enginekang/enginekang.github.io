# Local Jekyll builds only need the generated posts. The private Docs checkout
# is read exclusively by gen_resources.bat, never by a preview or Pages build.
Jekyll::Hooks.register :site, :after_reset do |site|
  script = site.in_source_dir("gen_resources.py")
  posts = site.in_source_dir("_posts")
  output = site.in_source_dir("resources.html")

  unless system("python", "-X", "utf8", script, "--input", posts, "--output", output)
    raise Jekyll::Errors::FatalException, "Failed to index HTML posts"
  end
end
