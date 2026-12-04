import MapKit
import SwiftUI

/// The Drive tab: where to, the route on a map, and the next turn. The same directions can be
/// started by voice ("take me to Home Depot"), which lands here too.
struct DriveView: View {
    @ObservedObject var navigator: Navigator
    @State private var destination = ""
    @State private var camera: MapCameraPosition = .userLocation(followsHeading: true, fallback: .automatic)
    @State private var savingName = ""
    @State private var showSave = false
    @State private var saveResult = ""
    @FocusState private var typing: Bool

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Map(position: $camera) {
                    UserAnnotation()
                    if let route = navigator.route {
                        MapPolyline(route.polyline).stroke(.blue, lineWidth: 6)
                    }
                }
                .mapControls { MapUserLocationButton() }
                if navigator.active {
                    turnPanel
                } else {
                    startPanel
                }
            }
            .navigationTitle(navigator.active ? navigator.destinationName : "Drive")
            .navigationBarTitleDisplayMode(.inline)
            .task { await navigator.loadPlaces() }
            .alert("Save where you are", isPresented: $showSave) {
                TextField("Name (e.g. Home, Gym)", text: $savingName)
                Button("Save") {
                    let name = savingName
                    savingName = ""
                    Task { saveResult = await navigator.saveHere(as: name) }
                }
                Button("Cancel", role: .cancel) { savingName = "" }
            } message: {
                Text("Jarvis will remember this place for directions and for noticing when you arrive or leave.")
            }
        }
    }

    private var turnPanel: some View {
        VStack(spacing: 10) {
            if let offer = navigator.offer {
                HStack {
                    Image(systemName: "bolt.car")
                    Text("Faster route\(offer.via): saves \(offer.minutes) min").font(.subheadline.weight(.semibold))
                    Spacer()
                    Button("Keep") { navigator.keepRoute() }
                    Button("Take it") { navigator.takeFaster() }.buttonStyle(.borderedProminent)
                }
                .padding(10)
                .background(Color.green.opacity(0.15), in: RoundedRectangle(cornerRadius: 10))
            }
            if let image = navigator.cardImage {
                // The same picture the glasses show.
                Image(uiImage: image)
                    .resizable()
                    .scaledToFit()
                    .clipShape(RoundedRectangle(cornerRadius: 12))
            } else {
            HStack(spacing: 16) {
                Image(systemName: navigator.arrowSymbol)
                    .font(.system(size: 44, weight: .bold))
                    .frame(width: 64)
                VStack(alignment: .leading, spacing: 2) {
                    Text(navigator.distanceText).font(.title2.weight(.semibold))
                    Text(navigator.instruction).font(.body).lineLimit(2)
                }
                Spacer()
            }
            }
            HStack {
                if !navigator.etaText.isEmpty {
                    Text("Arrive \(navigator.etaText)").foregroundStyle(.secondary)
                }
                Spacer()
                Button("End", role: .destructive) { navigator.stop() }
                    .buttonStyle(.borderedProminent)
            }
        }
        .padding(16)
        .background(.bar)
    }

    private var startPanel: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                TextField("Where to?", text: $destination)
                    .textFieldStyle(.roundedBorder)
                    .focused($typing)
                    .submitLabel(.go)
                    .onSubmit(go)
                Button("Go", action: go)
                    .buttonStyle(.borderedProminent)
                    .disabled(destination.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack {
                    ForEach(navigator.places) { place in
                        Button {
                            Task { await navigator.start(place.name) }
                        } label: {
                            Label(place.name, systemImage: icon(for: place.name))
                        }
                        .buttonStyle(.bordered)
                    }
                    Button { showSave = true } label: { Label("Save this spot", systemImage: "plus") }
                        .buttonStyle(.bordered)
                }
            }
            if !saveResult.isEmpty {
                Text(saveResult).font(.footnote).foregroundStyle(.secondary)
            }
            if !navigator.status.isEmpty {
                Text(navigator.status).font(.footnote).foregroundStyle(.secondary)
            }
            Text("Or tell Jarvis \u{201C}take me to…\u{201D}. With glasses mode on, turns are spoken in your ear and the next one shows on the display as it comes up.")
                .font(.footnote)
                .foregroundStyle(.secondary)
        }
        .padding(16)
        .background(.bar)
    }

    private func icon(for name: String) -> String {
        let n = name.lowercased()
        if n.hasPrefix("home") { return "house.fill" }
        if n.hasPrefix("work") || n.contains("office") { return "briefcase.fill" }
        return "mappin"
    }

    private func go() {
        typing = false
        let place = destination
        Task { await navigator.start(place) }
    }
}
