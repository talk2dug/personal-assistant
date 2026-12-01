import MWDATInputs
import SwiftUI
import UniformTypeIdentifiers

/// Meeting notes on the glasses while presenting: a vault note (routes/vault_notes.py), text
/// typed or pasted here (Apple Notes: copy, then Paste), or a text/Markdown file. The notes are
/// cut into glasses-sized pages; Neural Band swipes move through them (Glasses.showPrompter).

struct PrompterPage: Identifiable, Equatable {
    let id: Int
    let title: String
    let body: String
}

enum PrompterDeck {
    /// What fits the glasses' 600×600 display in body text, comfortably readable at a glance.
    static let maxChars = 220
    static let maxLines = 6

    static func pages(name: String, text: String) -> [PrompterPage] {
        var sections: [(title: String, units: [String])] = []
        var title = name
        var units: [String] = []
        func close() {
            if !units.isEmpty { sections.append((title, units)) }
            units = []
        }
        var lines = text.components(separatedBy: .newlines)
        // A pasted or opened Obsidian note's frontmatter (the vault route strips it already).
        if lines.first?.trimmingCharacters(in: .whitespaces) == "---",
           let end = lines.dropFirst().firstIndex(where: { $0.trimmingCharacters(in: .whitespaces) == "---" }) {
            lines.removeSubrange(0...end)
        }
        for raw in lines {
            var line = raw.trimmingCharacters(in: .whitespaces)
            if line.isEmpty || line == "---" || line == "***" { continue }
            if line.hasPrefix("#") {
                close()
                title = clean(String(line.drop(while: { $0 == "#" })).trimmingCharacters(in: .whitespaces))
                if title.isEmpty { title = name }
                continue
            }
            if let bullet = line.range(of: #"^([-*+]|\d+[.)])\s+(\[[ xX]\]\s+)?"#, options: .regularExpression) {
                line = "• " + line[bullet.upperBound...]
            }
            line = clean(line)
            if !line.isEmpty { units += split(line) }
        }
        close()

        var pages: [PrompterPage] = []
        for section in sections {
            var body: [String] = []
            func flush() {
                if !body.isEmpty { pages.append(PrompterPage(id: pages.count, title: section.title, body: body.joined(separator: "\n"))) }
                body = []
            }
            for unit in section.units {
                let length = (body + [unit]).joined(separator: "\n").count
                if !body.isEmpty && (length > maxChars || body.count >= maxLines) { flush() }
                body.append(unit)
            }
            flush()
        }
        return pages
    }

    /// Markdown and Obsidian syntax down to plain words.
    static func clean(_ text: String) -> String {
        var s = text
        s = s.replacingOccurrences(of: #"\[\[[^\]|]*\|([^\]]*)\]\]"#, with: "$1", options: .regularExpression)
        s = s.replacingOccurrences(of: #"\[\[([^\]]*)\]\]"#, with: "$1", options: .regularExpression)
        s = s.replacingOccurrences(of: #"!?\[([^\]]*)\]\([^)]*\)"#, with: "$1", options: .regularExpression)
        for mark in ["**", "__", "==", "`", "~~"] { s = s.replacingOccurrences(of: mark, with: "") }
        s = s.replacingOccurrences(of: #"^>\s*"#, with: "", options: .regularExpression)
        return s.trimmingCharacters(in: .whitespaces)
    }

    /// A line too long for one page, cut at sentences, then at words.
    static func split(_ line: String) -> [String] {
        guard line.count > maxChars else { return [line] }
        var out: [String] = []
        var current = ""
        var sentences: [String] = []
        line.enumerateSubstrings(in: line.startIndex..., options: .bySentences) { sub, _, _, _ in
            if let sub { sentences.append(sub.trimmingCharacters(in: .whitespaces)) }
        }
        for sentence in sentences {
            for piece in sentence.count > maxChars ? words(sentence) : [sentence] {
                if !current.isEmpty && current.count + 1 + piece.count > maxChars {
                    out.append(current)
                    current = ""
                }
                current = current.isEmpty ? piece : current + " " + piece
            }
        }
        if !current.isEmpty { out.append(current) }
        return out
    }

    private static func words(_ sentence: String) -> [String] {
        var out: [String] = []
        var current = ""
        for word in sentence.split(separator: " ") {
            if !current.isEmpty && current.count + 1 + word.count > maxChars {
                out.append(current)
                current = ""
            }
            current = current.isEmpty ? String(word) : current + " " + word
        }
        if !current.isEmpty { out.append(current) }
        return out
    }
}

struct VaultNote: Decodable, Identifiable {
    var id: String { path }
    let path: String
    let title: String
    let folder: String
    let updated: Int
}

@MainActor
final class PrompterModel: ObservableObject {
    @Published var name = ""
    @Published var pages: [PrompterPage] = []
    @Published var index = 0
    @Published private(set) var presenting = false
    @Published var notes: [VaultNote] = []
    @Published var query = ""
    @Published var loading = false
    @Published var error: String?
    @Published var endArmed = false
    @Published var draft = UserDefaults.standard.string(forKey: "prompterDraft") ?? "" {
        didSet { UserDefaults.standard.set(draft, forKey: "prompterDraft") }
    }

    private weak var app: AppModel?
    private var disarm: Task<Void, Never>?

    var page: PrompterPage? { pages.indices.contains(index) ? pages[index] : nil }

    // MARK: sources

    func searchVault() async {
        loading = true
        defer { loading = false }
        let q = query.trimmingCharacters(in: .whitespaces)
        let path = q.isEmpty ? "/api/headset/notes" : "/api/headset/notes?q=\(Self.escape(q))"
        do {
            notes = try await API.get(path, as: NoteList.self).notes
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    func open(_ note: VaultNote) async {
        loading = true
        defer { loading = false }
        do {
            let full = try await API.get("/api/headset/notes/read?path=\(Self.escape(note.path))", as: NoteText.self)
            load(name: note.title, text: full.text)
        } catch {
            self.error = error.localizedDescription
        }
    }

    func useDraft() {
        load(name: "My notes", text: draft)
    }

    func open(file url: URL) {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        guard let data = try? Data(contentsOf: url),
              let text = String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1) else {
            error = "That file isn't text."
            return
        }
        load(name: url.deletingPathExtension().lastPathComponent, text: text)
    }

    private func load(name: String, text: String) {
        let pages = PrompterDeck.pages(name: name, text: text)
        guard !pages.isEmpty else { error = "There's nothing to show in those notes."; return }
        self.name = name
        self.pages = pages
        index = 0
        error = nil
        // Picking notes is the "go": straight onto the glasses (2026-11-30: a Present button at the
        // foot of the list went unseen, and nothing ever showed).
        if let app { start(with: app) }
    }

    /// The app model, so loading notes can start presenting.
    func attach(_ app: AppModel) { self.app = app }

    // MARK: presenting

    func start(with app: AppModel) {
        guard !pages.isEmpty else { return }
        self.app = app
        if app.inConversation { app.endConversation() }     // Jarvis doesn't answer the room
        presenting = true
        app.glasses.onPrompterSwipe = { [weak self] direction in self?.swipe(direction) }
        show()
    }

    func stop() {
        presenting = false
        endArmed = false
        app?.glasses.onPrompterSwipe = nil
        app?.glasses.showPrompter(nil)
    }

    func next() { go(index + 1) }
    func back() { go(index - 1) }

    func go(_ i: Int) {
        index = min(max(0, i), pages.count - 1)
        endArmed = false
        if presenting { show() }
    }

    private func swipe(_ direction: NavDirection) {
        switch direction {
        case .right: next()
        case .left: back()
        case .down:
            // Twice to end, so a stray swipe mid-talk doesn't lose the notes.
            if endArmed { stop(); return }
            endArmed = true
            show()
            disarm?.cancel()
            disarm = Task { [weak self] in
                try? await Task.sleep(for: .seconds(3))
                guard !Task.isCancelled, let self, self.endArmed else { return }
                self.endArmed = false
                self.show()
            }
        default: break
        }
    }

    private func show() {
        guard let page else { return }
        let position = endArmed ? "Swipe down again to end" : "\(index + 1) / \(pages.count)"
        app?.glasses.showPrompter(.init(title: page.title, body: page.body, position: position))
    }

    private static func escape(_ s: String) -> String {
        s.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(CharacterSet(charactersIn: "-._~"))) ?? s
    }

    private struct NoteList: Decodable { let notes: [VaultNote] }
    private struct NoteText: Decodable { let text: String }
}

// MARK: - screens

struct TeleprompterView: View {
    @EnvironmentObject var app: AppModel
    @StateObject private var model = PrompterModel()

    var body: some View {
        NavigationStack {
            Group {
                if model.presenting { PresentingView(model: model) } else { picker }
            }
            .navigationTitle(model.presenting ? model.name : "Present")
        }
    }

    @State private var source = 0
    @State private var importing = false

    private var picker: some View {
        List {
            Section {
                Picker("Notes from", selection: $source) {
                    Text("Vault").tag(0)
                    Text("Type or paste").tag(1)
                }
                .pickerStyle(.segmented)
                Button { importing = true } label: { Label("Open a text or Markdown file", systemImage: "doc") }
            }
            if !model.pages.isEmpty { ready }
            if source == 0 { vault } else { typed }
            if let error = model.error {
                Section { Text(error).foregroundStyle(.red) }
            }
        }
        .fileImporter(isPresented: $importing,
                      allowedContentTypes: [.plainText, .text, UTType(filenameExtension: "md") ?? .text]) { result in
            if case .success(let url) = result { model.open(file: url) }
        }
        .task {
            model.attach(app)
            if model.notes.isEmpty { await model.searchVault() }
        }
    }

    private var vault: some View {
        Section {
            HStack {
                TextField("Search the vault", text: $model.query)
                    .textInputAutocapitalization(.never)
                    .onSubmit { Task { await model.searchVault() } }
                if model.loading { ProgressView() }
            }
            ForEach(model.notes) { note in
                Button { Task { await model.open(note) } } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(note.title).foregroundStyle(.primary)
                        Text(note.folder.isEmpty ? "Vault" : note.folder).font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
        } header: {
            Text(model.query.isEmpty ? "Recent notes" : "Matching notes")
        }
    }

    private var typed: some View {
        Section {
            TextEditor(text: $model.draft)
                .frame(minHeight: 220)
                .font(.body)
            HStack {
                Button("Paste") { if let s = UIPasteboard.general.string { model.draft = s } }
                Spacer()
                Button("Present these notes") { model.useDraft() }
                    .disabled(model.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            .buttonStyle(.borderless)
        } footer: {
            Text("From Apple Notes: copy the note, then Paste. A line starting with # begins a new section; - or • makes a bullet.")
        }
    }

    private var ready: some View {
        Section {
            Button {
                model.start(with: app)
            } label: {
                Label("Present \(model.name) again", systemImage: "eyeglasses").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            if !app.glasses.connected {
                Text("The glasses aren't connected; the notes will still show here.").font(.caption).foregroundStyle(.secondary)
            }
        } header: {
            Text("Last notes: \(model.pages.count) screens")
        }
    }
}

private struct PresentingView: View {
    @ObservedObject var model: PrompterModel

    var body: some View {
        VStack(spacing: 16) {
            if let page = model.page {
                VStack(alignment: .leading, spacing: 10) {
                    Text(page.title).font(.title2.bold())
                    Text(page.body).font(.title3)
                    Spacer(minLength: 0)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .padding()
                .background(.quaternary, in: RoundedRectangle(cornerRadius: 16))
            }
            if model.pages.indices.contains(model.index + 1) {
                Text("Next: \(model.pages[model.index + 1].body)")
                    .font(.caption).foregroundStyle(.secondary).lineLimit(2)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            HStack {
                Button { model.back() } label: { Image(systemName: "chevron.left").frame(width: 60, height: 44) }
                    .disabled(model.index == 0)
                Spacer()
                Text("\(model.index + 1) / \(model.pages.count)").monospacedDigit()
                Spacer()
                Button { model.next() } label: { Image(systemName: "chevron.right").frame(width: 60, height: 44) }
                    .disabled(model.index >= model.pages.count - 1)
            }
            .buttonStyle(.bordered)
            Button(role: .destructive) { model.stop() } label: { Text("End").frame(maxWidth: .infinity) }
                .buttonStyle(.bordered)
            Text("On the Neural Band: swipe right for the next screen, left to go back, down twice to end.")
                .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center)
        }
        .padding()
    }
}
