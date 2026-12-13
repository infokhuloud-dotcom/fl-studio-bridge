#!/bin/sh
# Build "FL Coach.app" next to this script (macOS, needs Xcode command line tools).
set -e
cd "$(dirname "$0")"
APP="FL Coach.app"
rm -rf "$APP"; mkdir -p "$APP/Contents/MacOS"
swiftc -O FLCoach.swift -o "$APP/Contents/MacOS/FLCoach" -framework Cocoa -framework WebKit
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>FLCoach</string>
<key>CFBundleIdentifier</key><string>local.flcoach</string>
<key>CFBundleName</key><string>FL Coach</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CoachDir</key><string>$(cd .. && pwd)</string>
</dict></plist>
PLIST
codesign -s - --force "$APP" >/dev/null 2>&1 || true
echo "Built $(pwd)/$APP"
