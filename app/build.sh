#!/bin/sh
# Builds "Claude Hub.app" into ~/Applications from app/main.swift and app/hub.icns.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/Applications/Claude Hub.app"

# Compile first, so a failed build leaves the installed app alone.
BIN="$(mktemp -d)/ClaudeHub"
swiftc -O -o "$BIN" "$HERE/main.swift" -framework Cocoa -framework WebKit -framework UserNotifications

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
mv "$BIN" "$APP/Contents/MacOS/ClaudeHub"
cp "$HERE/hub.icns" "$APP/Contents/Resources/hub.icns"

cat > "$APP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Claude Hub</string>
  <key>CFBundleDisplayName</key><string>Claude Hub</string>
  <key>CFBundleIdentifier</key><string>com.claudehub.app</string>
  <key>CFBundleExecutable</key><string>ClaudeHub</string>
  <key>CFBundleIconFile</key><string>hub</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>3</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
  <key>NSAppTransportSecurity</key>
  <dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict>
</plist>
EOF

codesign --force --sign - "$APP"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP"
echo "Built $APP"
