import SwiftUI

@main
struct JarvisApp: App {
    @UIApplicationDelegateAdaptor(PushDelegate.self) private var pushDelegate
    @StateObject private var model: AppModel
    @Environment(\.scenePhase) private var scenePhase

    init() {
        Glasses.configure()         // Meta's SDK, once, before anything touches it
        _model = StateObject(wrappedValue: AppModel())
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(model)
                .preferredColorScheme(.dark)
                .onOpenURL { Glasses.handle(url: $0) }   // Meta AI returning from registration
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { model.resume() }
        }
    }
}

struct RootView: View {
    @EnvironmentObject var model: AppModel
    @StateObject private var boardModel = BoardModel()

    var body: some View {
        #if DEBUG
        // Simulator testing without pairing: launch with SIMCTL_CHILD_JARVIS_SCREEN=rovers or studio.
        if ProcessInfo.processInfo.environment["JARVIS_SCREEN"] == "rovers" {
            RoversView()
        } else if ProcessInfo.processInfo.environment["JARVIS_SCREEN"] == "studio" {
            StudioView()
        } else {
            main
        }
        #else
        main
        #endif
    }

    @ViewBuilder private var main: some View {
        switch model.phase {
        case .ready, .connecting:
            TabView {
                Tab("Talk", systemImage: "waveform") { ChatView() }
                Tab("Today", systemImage: "calendar") { TodayView() }
                Tab("Drive", systemImage: "car") { DriveView(navigator: model.navigator) }
                Tab("Home", systemImage: "house") { HomeView() }
                Tab("Printers", systemImage: "printer") { PrintersView() }
                Tab("Scan", systemImage: "camera.metering.matrix") { ScanView() }
                Tab("Present", systemImage: "text.alignleft") { TeleprompterView() }
                if UIDevice.current.userInterfaceIdiom == .pad {
                    // The iPad does more than the phone (his call, 2026-11-29): its own screens live here.
                    TabSection("iPad") {
                        Tab("Rovers", systemImage: "car.rear.and.tire.marks") { RoversView() }
                        Tab("Studio", systemImage: "cube.transparent") { StudioView() }
                    }
                }
            }
            // A tab bar on the iPhone; on the iPad a top bar that opens into a sidebar.
            .tabViewStyle(.sidebarAdaptable)
            .environmentObject(boardModel)
            .task {
                // The board behind Today and Home, every minute like the glasses.
                while !Task.isCancelled {
                    await boardModel.refresh()
                    try? await Task.sleep(for: .seconds(60))
                }
            }
        default:
            PairingView()
        }
    }
}
