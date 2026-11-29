import SwiftUI
import UserNotifications

/// Push notifications from Jarvis (assistant/core/apns.py): ask once, hand the APNs token to
/// /api/headset/push/register, and show notifications even while the app is open. When the
/// Meta AI app mirrors this app's notifications, they show on the glasses too.
final class PushDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    /// Debug builds get tokens from Apple's sandbox; release builds from production.
    #if DEBUG
    static let environment = "sandbox"
    #else
    static let environment = "production"
    #endif

    static var token: String? {
        get { UserDefaults.standard.string(forKey: "apnsToken") }
        set { UserDefaults.standard.set(newValue, forKey: "apnsToken") }
    }

    /// The last notification tapped, for the Talk tab to show in full.
    static var onOpen: ((String) -> Void)?

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    /// Ask (the first time only), then register; iOS hands the token back below.
    static func enable() async -> Bool {
        let center = UNUserNotificationCenter.current()
        let granted = (try? await center.requestAuthorization(options: [.alert, .sound, .badge])) ?? false
        if granted {
            await MainActor.run { UIApplication.shared.registerForRemoteNotifications() }
        }
        return granted
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        let hex = deviceToken.map { String(format: "%02x", $0) }.joined()
        Self.token = hex
        Task { await Self.sendToken() }
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        print("[push] registration failed: \(error)")
    }

    /// Tell Jarvis where to push. Safe to repeat: the server keeps one row per token.
    /// nil when Jarvis has this phone's token, else what went wrong.
    @discardableResult
    static func sendToken() async -> String? {
        guard Settings.token != nil else { return "This phone isn't paired." }
        guard let token else { return "iOS hasn't given the app a push token yet. Turn on notifications." }
        do {
            try await API.post("/api/headset/push/register", ["token": token, "environment": environment])
            print("[push] registered with Jarvis (\(environment))")
            return nil
        } catch API.Failure.status(405, _) {
            return "Jarvis's server doesn't have push yet. Restart JarvisWeb."
        } catch {
            print("[push] couldn't register with Jarvis: \(error)")
            return "Couldn't register with Jarvis: \(error.localizedDescription)"
        }
    }

    // Shown as a banner even with the app open.
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        let body = response.notification.request.content.body
        DispatchQueue.main.async { Self.onOpen?(body) }
        completionHandler()
    }
}
