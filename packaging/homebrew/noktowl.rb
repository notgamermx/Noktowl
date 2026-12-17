# Homebrew cask template, filled at release: the Release workflow sets `version`
# and `sha256` (the SHA-256 of NoktOwl-macOS.dmg as listed in SHA256SUMS) and
# attaches the filled noktowl.rb to the release. The zero placeholder below
# never matches a real download, so an unfilled cask fails closed.
cask "noktowl" do
  version "0.0.0"
  sha256 "0000000000000000000000000000000000000000000000000000000000000000"

  url "https://github.com/noktowl/noktowl/releases/download/v#{version}/NoktOwl-macOS.dmg",
      verified: "github.com/noktowl/noktowl/"
  name "NoktOwl"
  desc "Open-source voice and screen agent that clicks and types in your apps"
  homepage "https://noktowl.run/"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on arch: :arm64
  depends_on macos: ">= :sonoma"

  app "NoktOwl.app"

  zap trash: [
    "~/.config/noktowl",
    "~/.noktowl",
    "~/Library/Application Support/NoktOwl",
    "~/Library/Logs/NoktOwl",
    "~/Library/Preferences/ai.noktowl.app.plist",
  ]

  caveats <<~EOS
    NoktOwl is not notarized yet. The first time you open it, macOS blocks it:
    open System Settings > Privacy & Security and click Open Anyway.
  EOS
end
