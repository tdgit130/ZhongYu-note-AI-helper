from urllib.parse import urlsplit


def page_images(resources, *, screenshots, limit=None):
    """Keep the service's order within a page, and numeric reader order across pages."""
    pages = {}
    for row in resources:
        url = (row.get('ossImageUrl') or '').strip()
        if not url.startswith(('https://', 'http://')) or row.get('wasDeleted') is True:
            continue
        name = urlsplit(url).path.rsplit('/', 1)[-1].lower()
        if not name.endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif')):
            continue
        try:
            index = int(row.get('pageIndex') or 0)
        except (TypeError, ValueError):
            index = 0
        photos, shots = pages.setdefault(index, ([], []))
        if name == 'screenshot.png':
            shots.append(url)
        elif str(row.get('resourceType') or 0) != '1':
            photos.append(url)

    if not screenshots and not any(photos for photos, shots in pages.values()):
        return []
    images = []
    for index in sorted(pages):
        photos, shots = pages[index]
        if screenshots:
            images.extend(shots[:1])
        else:
            images.extend(dict.fromkeys(photos or shots[:1]))
    return images[:limit]
