import Foundation
import Security

/// Where Jarvis lives and the paired-device token, which the app keeps in the Keychain.
enum Settings {
    static let defaultServer = "http://100.111.112.87:8080"   // jarvisbox on the tailnet

    static var server: String {
        get { UserDefaults.standard.string(forKey: "server") ?? defaultServer }
        set { UserDefaults.standard.set(newValue, forKey: "server") }
    }

    static var speakReplies: Bool {
        get { UserDefaults.standard.object(forKey: "speakReplies") as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: "speakReplies") }
    }

    static var baseURL: URL? { URL(string: server.trimmingCharacters(in: .whitespacesAndNewlines)) }

    // MARK: token (Keychain)

    private static let account = "jarvis_device_token"

    static var token: String? {
        get {
            #if DEBUG
            // Simulator testing against a local JarvisWeb: SIMCTL_CHILD_JARVIS_TEST_TOKEN=<token>.
            if let test = ProcessInfo.processInfo.environment["JARVIS_TEST_TOKEN"], !test.isEmpty { return test }
            #endif
            let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                        kSecAttrAccount as String: account,
                                        kSecReturnData as String: true]
            var item: CFTypeRef?
            guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess,
                  let data = item as? Data else { return nil }
            return String(data: data, encoding: .utf8)
        }
        set {
            let base: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                       kSecAttrAccount as String: account]
            SecItemDelete(base as CFDictionary)
            guard let newValue, let data = newValue.data(using: .utf8) else { return }
            var add = base
            add[kSecValueData as String] = data
            add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            SecItemAdd(add as CFDictionary, nil)
        }
    }
}
