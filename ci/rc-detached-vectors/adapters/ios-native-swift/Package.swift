// swift-tools-version:5.9

// A JSON-lines adapter for the ios-native Swift verifier. The verifier package
// comes from IOS_NATIVE_DIR (the ios-native folder of libdd-rc-mobile-spike).
// This package does not change it.

import Foundation
import PackageDescription

let nativeDir = ProcessInfo.processInfo.environment["IOS_NATIVE_DIR"] ?? "../../../../../libdd-rc-mobile-spike/ios-native"

let package = Package(
    name: "IOSNativeAdapter",
    platforms: [.macOS("13.0")],
    dependencies: [
        .package(name: "FFESignedPayload", path: nativeDir),
    ],
    targets: [
        .executableTarget(
            name: "IOSNativeAdapter",
            dependencies: [.product(name: "FFESignedPayload", package: "FFESignedPayload")]
        ),
    ]
)
