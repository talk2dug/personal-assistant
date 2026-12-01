import SwiftUI

// MARK: pairing

struct PairingView: View {
    @EnvironmentObject var model: AppModel
    @State private var showSettings = false

    var body: some View {
        NavigationStack {
            VStack(spacing: 28) {
                Spacer()
                Orb(state: "idle", hearing: false).frame(width: 120, height: 120)
                switch model.phase {
                case .pairing(let code):
                    Text("Approve this code on the Command Center")
                        .font(.headline)
                        .multilineTextAlignment(.center)
                    Text(code)
                        .font(.system(size: 48, weight: .semibold, design: .monospaced))
                        .kerning(6)
                    Text("Or tell Jarvis: \"approve headset \(code)\"")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    ProgressView()
                case .failed(let why):
                    Text(why).multilineTextAlignment(.center).foregroundStyle(.orange)
                    actions
                default:
                    Text("Pair this \(UIDevice.current.model) with Jarvis").font(.title3.weight(.semibold))
                    Text("This \(UIDevice.current.model) needs Tailscale on.")
                        .font(.footnote).foregroundStyle(.secondary)
                    actions
                }
                Spacer()
            }
            .padding(24)
            .toolbar {
                Button { showSettings = true } label: { Image(systemName: "gearshape") }
            }
            .sheet(isPresented: $showSettings) { SettingsView() }
        }
    }

    @ViewBuilder private var actions: some View {
        Button("Pair with Jarvis") { model.pair() }
            .buttonStyle(.borderedProminent)
        if Settings.token != nil {
            Button("Reconnect") { model.connect() }
        }
    }
}

// MARK: chat

struct ChatView: View {
    @EnvironmentObject var model: AppModel
    @State private var draft = ""
    @State private var showSettings = false
    @FocusState private var typing: Bool

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 10) {
                            ForEach(model.items) { item in
                                Bubble(item: item).id(item.id)
                            }
                        }
                        .padding(16)
                    }
                    .onChange(of: model.items) { _, items in
                        if let last = items.last {
                            withAnimation { proxy.scrollTo(last.id, anchor: .bottom) }
                        }
                    }
                }
                controls
            }
            .navigationTitle("Jarvis")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    if model.phase == .connecting {
                        ProgressView()
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showSettings = true } label: { Image(systemName: "gearshape") }
                }
            }
            .sheet(isPresented: $showSettings) { SettingsView() }
            .sheet(item: $model.card) { card in CardView(card: card) }
        }
    }

    private var controls: some View {
        VStack(spacing: 12) {
            Button { model.toggleConversation() } label: {
                Orb(state: model.state, hearing: model.hearing).frame(width: 84, height: 84)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(model.inConversation ? "End the conversation" : "Talk to Jarvis")
            Text(statusLine).font(.footnote).foregroundStyle(.secondary)
            HStack {
                TextField("Message Jarvis", text: $draft, axis: .vertical)
                    .lineLimit(1...4)
                    .textFieldStyle(.roundedBorder)
                    .focused($typing)
                    .submitLabel(.send)
                    .onSubmit(sendDraft)
                Button(action: sendDraft) { Image(systemName: "arrow.up.circle.fill").font(.title2) }
                    .disabled(draft.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .background(.bar)
    }

    private var statusLine: String {
        if model.phase == .connecting { return "Connecting…" }
        switch model.state {
        case "listening": return model.hearing ? "Hearing you…" : "Listening. Say \"we're done\" to end."
        case "thinking": return "Thinking…"
        case "speaking": return "Speaking. Talk to interrupt."
        default: return "Tap the orb to talk"
        }
    }

    private func sendDraft() {
        model.send(text: draft)
        draft = ""
    }
}

struct Bubble: View {
    let item: ChatItem

    var body: some View {
        switch item.who {
        case .note:
            Text(item.text)
                .font(.footnote)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity)
        case .me:
            HStack {
                Spacer(minLength: 48)
                Text(item.text)
                    .padding(10)
                    .background(Color.accentColor.opacity(0.85), in: RoundedRectangle(cornerRadius: 14))
            }
        case .jarvis:
            HStack {
                Text(item.text)
                    .textSelection(.enabled)
                    .padding(10)
                    .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 14))
                Spacer(minLength: 48)
            }
        }
    }
}

/// Jarvis's orb: dim when idle, breathing while listening, pulsing while thinking/speaking.
struct Orb: View {
    let state: String
    let hearing: Bool
    @State private var pulse = false

    private var color: Color {
        switch state {
        case "listening": return hearing ? .green : .cyan
        case "thinking": return .purple
        case "speaking": return .blue
        default: return .gray
        }
    }

    var body: some View {
        ZStack {
            Circle().fill(color.opacity(0.25)).scaleEffect(pulse && state != "idle" ? 1.15 : 0.9)
            Circle().fill(RadialGradient(colors: [.white.opacity(0.9), color], center: .center,
                                         startRadius: 2, endRadius: 40))
                .padding(14)
        }
        .animation(.easeInOut(duration: state == "thinking" ? 0.5 : 1.1).repeatForever(autoreverses: true),
                   value: pulse)
        .onAppear { pulse = true }
    }
}

// MARK: cards

struct CardView: View {
    let card: Card
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if card.kind == "document", let doc = card.doc {
                        ForEach(0..<max(card.pages, 1), id: \.self) { page in
                            AsyncImage(url: pageURL(doc: doc, page: page)) { image in
                                image.resizable().scaledToFit()
                            } placeholder: {
                                ProgressView().frame(maxWidth: .infinity, minHeight: 200)
                            }
                        }
                    } else {
                        Text(card.body).textSelection(.enabled)
                    }
                }
                .padding(16)
            }
            .navigationTitle(card.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Done") { dismiss() } }
        }
    }

    private func pageURL(doc: String, page: Int) -> URL? {
        guard let base = Settings.baseURL, let token = Settings.token,
              var parts = URLComponents(url: base.appending(path: "/api/headset/docs/\(doc)/page/\(page)"),
                                        resolvingAgainstBaseURL: false) else { return nil }
        parts.queryItems = [URLQueryItem(name: "token", value: token)]
        return parts.url
    }
}

// MARK: settings

struct SettingsView: View {
    @EnvironmentObject var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var server = Settings.server

    var body: some View {
        NavigationStack {
            Form {
                Section("Jarvis server") {
                    TextField("http://100.111.112.87:8080", text: $server)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                }
                Section {
                    Toggle("Speak replies", isOn: $model.speakReplies)
                }
                Section {
                    LabeledContent("Status", value: model.pushStatus.isEmpty ? "–" : model.pushStatus)
                    Button("Send a test notification") { Task { await model.testPush() } }
                    if !model.pushEnabled {
                        Button("Turn on notifications") { Task { await model.setUpPush() } }
                    }
                } header: {
                    Text("Notifications")
                } footer: {
                    Text("To see them on your glasses, turn on Jarvis under Notifications in the Meta AI app.")
                }
                GlassesSettings(glasses: model.glasses, glassesMode: $model.glassesMode)
                if Settings.token != nil {
                    Section {
                        Button("Unpair this \(UIDevice.current.model)", role: .destructive) {
                            model.unpair()
                            dismiss()
                        }
                    }
                }
            }
            .navigationTitle("Settings")
            .toolbar {
                Button("Done") {
                    if server != Settings.server {
                        Settings.server = server
                        model.connect()
                    }
                    dismiss()
                }
            }
        }
    }
}

// MARK: glasses

struct GlassesSettings: View {
    @ObservedObject var glasses: Glasses
    @Binding var glassesMode: Bool

    var body: some View {
        Section {
            Toggle("Glasses mode", isOn: $glassesMode)
            LabeledContent("Status", value: glasses.status)
            if glasses.connected { LabeledContent("Gestures", value: glasses.gestures) }
            if !glasses.registered {
                Button("Register with Meta AI") { Task { await glasses.register() } }
            } else if glasses.connected {
                if !glasses.cameraAllowed {
                    Button("Allow the glasses' camera") { Task { await glasses.allowCamera() } }
                }
                if glasses.paused {
                    Button("Bring Jarvis back to the glasses") { glasses.bringBack() }
                } else {
                    Button("Step aside (free the glasses' buttons)") { glasses.stepAside() }
                }
                Button("Disconnect", role: .destructive) { glasses.disconnect() }
            } else {
                Button("Connect") { Task { await glasses.connect() } }
            }
        } header: {
            Text("Meta glasses")
        } footer: {
            Text("Turn on Developer Mode in the Meta AI app first (Settings › your glasses › Developer Mode). In glasses mode Jarvis talks in your ear, shows his replies on the display, and looks through the glasses' camera.")
        }
    }
}
