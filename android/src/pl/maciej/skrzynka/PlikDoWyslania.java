package pl.maciej.skrzynka;

import android.content.ContentResolver;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.webkit.MimeTypeMap;

/** Metadane pojedynczego pliku przekazanego przez ContentResolver. */
final class PlikDoWyslania {
    final Uri uri;
    final String nazwa;
    final String mime;

    PlikDoWyslania(Uri uri, String nazwa, String mime) {
        this.uri = uri;
        this.nazwa = nazwa;
        this.mime = mime;
    }

    static PlikDoWyslania zUri(ContentResolver cr, Uri uri, String zapasowyMime) {
        String mime = cr.getType(uri);
        if (mime == null || mime.trim().isEmpty()) {
            if (zapasowyMime != null && !zapasowyMime.trim().isEmpty() && !"*/*".equals(zapasowyMime.trim())) {
                mime = zapasowyMime.trim();
            } else {
                mime = "application/octet-stream";
            }
        }

        String nazwa = null;
        try (Cursor cursor = cr.query(uri, new String[] {OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                int idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (idx >= 0) {
                    nazwa = cursor.getString(idx);
                }
            }
        } catch (Exception ignored) {
            // Niektóre dostawcy nie obsługują projekcji DISPLAY_NAME.
        }

        if (nazwa == null || nazwa.trim().isEmpty()) {
            String segment = uri.getLastPathSegment();
            if (segment != null) {
                int slash = Math.max(segment.lastIndexOf('/'), segment.lastIndexOf('\\'));
                nazwa = slash >= 0 ? segment.substring(slash + 1) : segment;
            }
        }
        if (nazwa == null || nazwa.trim().isEmpty()) {
            nazwa = "plik";
        } else {
            nazwa = nazwa.trim();
        }

        if (!nazwa.contains(".")) {
            String ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mime);
            if (ext != null && !ext.isEmpty()) {
                nazwa = nazwa + "." + ext;
            }
        }

        return new PlikDoWyslania(uri, nazwa, mime);
    }
}
