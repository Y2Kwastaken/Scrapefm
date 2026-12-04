import QtQuick
import LastfmScrape

// Put inside a list row (layouts ignore handlers): a click opens the artist's page, a right-click
// the shared artist/track menu (Explore.showMenu). Nothing without an artist.
TapHandler {
    id: handler
    property string artist: ""
    property string track: ""
    property bool opensArtist: true

    enabled: artist !== ""
    acceptedButtons: Qt.LeftButton | Qt.RightButton
    cursorShape: opensArtist ? Qt.PointingHandCursor : Qt.ArrowCursor
    onTapped: (eventPoint, button) => {
        if (button === Qt.RightButton)
            Explore.showMenu(handler.artist, handler.track)
        else if (handler.opensArtist)
            Explore.openArtist(handler.artist)
    }
}
