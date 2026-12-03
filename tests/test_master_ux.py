from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_dashboard_has_one_accessible_search_and_distinct_message_bell_controls(
    client, login
):
    login()

    response = client.get("/user_dashboard")
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    assert body.count('id="globalSearch"') == 1
    assert body.count('id="openMessaging"') == 1
    assert body.count('id="notificationDropdown"') == 1
    assert 'aria-label="Messages, no unread messages"' in body
    assert 'aria-label="Notifications"' in body
    assert 'bg-purple-50' in body
    assert 'bg-amber-50' in body


def test_social_bell_uses_server_destination_instead_of_actor_profile():
    source = (PROJECT_ROOT / "static" / "assets" / "js" / "dashboard.js").read_text()

    assert "notification.url || ''" in source
    assert "window.location.assign(destination)" in source
    assert "if (type === 'friend_request' && actorId)" in source
    assert "/dashboard?open_chat=" not in source
    assert "/user_dashboard?chat=${encodeURIComponent(userId)}" in source


def test_deep_link_focus_and_polish_assets_load_once():
    base = (PROJECT_ROOT / "templates" / "base.html").read_text()
    dashboard = (PROJECT_ROOT / "templates" / "user_dashboard.html").read_text()

    assert base.count("assets/js/deep_link_focus.js") == 1
    assert dashboard.count("assets/css/dashboard_redesign.css") == 1
    assert 'max-w-xl' in dashboard
    assert 'justify-start' in dashboard


def test_dashboard_header_and_feed_use_shared_color_polish_hooks():
    dashboard = (PROJECT_ROOT / "templates" / "user_dashboard.html").read_text()
    partial = (PROJECT_ROOT / "templates" / "_posts_partial.html").read_text()
    css = (
        PROJECT_ROOT / "static" / "assets" / "css" / "dashboard_redesign.css"
    ).read_text()

    for control_id in ("birthdayShortcut", "openMessaging", "notificationDropdown"):
        assert dashboard.count(f'id="{control_id}"') == 1
    assert dashboard.count('id="unreadMessagesBadge"') == 1
    assert dashboard.count('id="notificationBadge"') == 1
    assert "post-author-avatar" in dashboard
    assert "chime-btn" in dashboard
    assert "post-author-avatar" in partial
    assert "chime-btn" in partial
    assert "flex flex-wrap justify-between gap-1" in partial

    assert "nav .dashboard-nav-icon" in css
    assert "nav #birthdayShortcut > i" in css
    assert "nav #openMessaging > i" in css
    assert "nav #notificationDropdown > i" in css
    assert ".notification-badge," in css
    assert ".post-card .like-btn" in css
    assert ".post-card .chime-btn" in css
    assert ".post-card .repost-btn" in css
    assert ".post-card .share-btn" in css
    assert "linear-gradient(135deg, #7c3aed, #ec4899)" in css


def test_dashboard_composer_actions_use_one_safe_initialization_path():
    dashboard = (PROJECT_ROOT / "templates" / "user_dashboard.html").read_text()
    dashboard_js = (
        PROJECT_ROOT / "static" / "assets" / "js" / "dashboard.js"
    ).read_text()

    for action in ("photo", "video", "poll", "feeling", "post"):
        assert dashboard.count(f'data-composer-action="{action}"') == 1
    assert dashboard.count('id="composerActionNotice"') == 1
    assert 'data-composer-action="photo"' in dashboard
    assert "document.getElementById('photoInput').click()" not in dashboard
    assert "function openPostComposerAction(action = 'post')" in dashboard_js
    assert "event.target.closest('[data-composer-action]')" in dashboard_js
    assert "openPostComposerAction(trigger.dataset.composerAction);" in dashboard_js
    assert "const mediaInput = document.getElementById('mediaInput');" in dashboard_js
    assert "mediaInput.accept = 'image/*';" in dashboard_js
    assert "mediaInput.click();" in dashboard_js
    assert "window.openEmojiPicker();" in dashboard_js
    assert (
        "mediaInput.accept = 'video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm';"
        in dashboard_js
    )
    assert "Poll posts are not currently supported." in dashboard_js
    assert 'type="button" class="kb-composer-btn video"' in dashboard
    assert 'type="button" class="kb-composer-btn poll"' in dashboard
    assert 'type="button" class="kb-composer-btn feeling"' in dashboard
    assert 'type="button" class="kb-post-btn"' in dashboard


def test_group_discovery_uses_direct_links_and_bounded_full_page_load():
    groups = (PROJECT_ROOT / "templates" / "groups.html").read_text()

    assert "fetch('/groups/all?per_page=100'" in groups
    assert 'href="/groups/${encodeURIComponent(group.id)}"' in groups
    assert 'onclick="viewGroup(${group.id})"' not in groups
    assert 'onclick="loadGroups()"' in groups


def test_desktop_header_actions_render_once_in_the_required_order():
    dashboard = (PROJECT_ROOT / "templates" / "user_dashboard.html").read_text()
    header = dashboard.split("<nav", 1)[1].split("</nav>", 1)[0]

    gift = header.index('id="birthdayShortcut"')
    messages = header.index('id="openMessaging"')
    notifications = header.index('id="notificationDropdown"')
    profile = header.index("data-header-profile")
    assert gift < messages < notifications < profile

    assert header.count('id="birthdayShortcut"') == 1
    assert header.count('id="openMessaging"') == 1
    assert header.count('id="notificationDropdown"') == 1
    assert header.count('id="unreadMessagesBadge"') == 1
    assert header.count('id="notificationBadge"') == 1
    assert 'onclick="window.openMessenger()"' in header
    assert 'data-kb-toggle="dropdown"' in header

    css = (
        PROJECT_ROOT / "static" / "assets" / "css" / "dashboard_redesign.css"
    ).read_text()
    assert "@media (min-width: 769px)" in css
    assert "nav .header-actions" in css
    assert "nav #openMessaging," in css
    assert "nav #notificationDropdown" in css


def test_messenger_close_icon_is_black_without_changing_its_handler():
    dashboard = (PROJECT_ROOT / "templates" / "user_dashboard.html").read_text()
    messenger = dashboard.split('id="messengerPopup"', 1)[1].split(
        "<!-- Friends List -->", 1
    )[0]

    assert messenger.count('onclick="closeMessenger()"') == 1
    assert '<i class="bi bi-x-lg" style="color: #111827;"></i>' in messenger


def test_upcoming_birthday_control_is_removed_without_removing_birthday_ui():
    dashboard = (PROJECT_ROOT / "templates" / "user_dashboard.html").read_text()
    assert "View All Upcoming Birthdays" not in dashboard
    assert "View Upcoming Birthday" not in dashboard
    assert 'id="birthdayNotificationPopup"' in dashboard
    assert 'id="birthdayCalendarModal"' in dashboard


def test_promotional_carousel_has_both_slides_and_resilient_controls():
    dashboard = (PROJECT_ROOT / "templates" / "user_dashboard.html").read_text()
    css = (
        PROJECT_ROOT / "static" / "assets" / "css" / "dashboard_redesign.css"
    ).read_text()

    # Carousel container and navigation
    assert dashboard.count('id="kbWelcomeCarousel"') == 1
    assert 'class="kb-carousel-arrow prev"' in dashboard
    assert 'class="kb-carousel-arrow next"' in dashboard
    assert 'class="kb-carousel-dots"' in dashboard

    # Slide 1: Welcome banner artwork
    assert 'kb-carousel-slide-welcome' in dashboard
    assert 'Welcome to Kimbela!' in dashboard
    assert 'Connect, share and be part of something bigger.' in dashboard
    assert 'Start Posting &rarr;' in dashboard
    assert 'assets/img/banner-welcome.jpg' in dashboard

    # Slide 2: Advertise banner artwork
    assert 'kb-carousel-slide-ad' in dashboard
    assert 'Advertise on Kimbela' in dashboard
    assert 'Reach thousands of customers and grow your business today.' in dashboard
    assert 'Start Advertising →' in dashboard
    assert 'assets/img/banner-advertise-wide.jpg' in dashboard
    assert 'assets/img/banner-marketplace.jpg' in dashboard
    assert 'assets/img/banner-matchmaking.jpg' in dashboard
    assert 'assets/img/banner-advertise-square.jpg' in dashboard

    # CSS track & slide dimensioning for smooth hardware-accelerated transitions
    assert ".kb-carousel-track {" in css
    assert "width: 200%;" in css
    assert "flex: 0 0 50%;" in css
    assert ".kb-carousel-full-img {" in css
    assert "aspect-ratio: 8 / 3 !important;" in css

    # JS controller resiliency
    assert "initKimbelaCarouselBootstrap" in dashboard
    assert "translate3d" in dashboard

    # Create/Edit post modal keeps Post Now footer pinned inside viewport
    assert 'id="postModal"' in dashboard
    assert 'modal-footer flex-shrink-0' in dashboard
    assert 'max-h-[65vh]' not in dashboard
    assert "#postModal .modal-dialog," in css
    assert "max-height: calc(100dvh - 1.5rem) !important;" in css
    assert "#postModal .modal-body," in css
    assert "overflow-y: auto !important;" in css
