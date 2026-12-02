import SwiftUI

@main
struct SilentPodsApp: App {
    @StateObject private var bridge = Bridge()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(bridge)
                .onOpenURL { bridge.handle(url: $0) }
                .onAppear { bridge.start() }
                .onChange(of: scenePhase) { phase in
                    // Keep the screen on while the app is open: iOS pauses AirPods motion in the background.
                    UIApplication.shared.isIdleTimerDisabled = (phase == .active)
                }
        }
    }
}
