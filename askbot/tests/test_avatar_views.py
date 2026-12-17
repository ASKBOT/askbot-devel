"""Tests for avatar views and their access rules."""
import io
import shutil
import tempfile
from unittest.mock import Mock

from avatar.models import Avatar
from django.core.files.base import ContentFile
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from django.urls import reverse
from PIL import Image

from askbot.tests.utils import AskbotTestCase, with_settings
from askbot.views.avatar_views import avatar_manager_required


class TestAvatarManagerRequiredDecorator(AskbotTestCase):
    """Tests for the avatar_manager_required decorator."""

    def setUp(self):
        self.factory = RequestFactory()
        # First user is automatically made admin by make_admin_if_first_user signal
        self.admin = self.create_user('admin_user')
        self.user1 = self.create_user('user1')
        self.user2 = self.create_user('user2')
        self.mod = self.create_user('mod', status='m')
        self.mod2 = self.create_user('mod2', status='m')

        # Create a simple view to decorate
        @avatar_manager_required
        def dummy_view(request, user_id=None):
            return HttpResponse('OK')

        self.dummy_view = dummy_view

    def test_denies_access_to_other_users_resource(self):
        """Authenticated user cannot access another user's resource."""
        request = self.factory.get('/fake/')
        request.user = self.user1  # user1 is NOT admin (second user created)

        response = self.dummy_view(request, user_id=self.user2.id)

        self.assertEqual(response.status_code, 403)

    def test_allows_owner_access(self):
        """User can access their own resource."""
        request = self.factory.get('/fake/')
        request.user = self.user1

        response = self.dummy_view(request, user_id=self.user1.id)

        self.assertEqual(response.status_code, 200)

    def test_allows_admin_access_to_any_resource(self):
        """Admin can access any user's resource."""
        request = self.factory.get('/fake/')
        request.user = self.admin  # First user is auto-admin

        response = self.dummy_view(request, user_id=self.user2.id)

        self.assertEqual(response.status_code, 200)

    def test_redirects_unauthenticated_user(self):
        """Unauthenticated user is redirected to login."""
        request = self.factory.get('/fake/')
        request.user = Mock()
        request.user.is_authenticated = False

        response = self.dummy_view(request, user_id=self.user1.id)

        self.assertEqual(response.status_code, 302)

    def test_denies_access_with_string_user_id(self):
        """Authenticated user cannot access another user's resource via string ID (URL param)."""
        request = self.factory.get('/fake/')
        request.user = self.user1

        # Simulate how Django URL routing passes user_id as string
        response = self.dummy_view(request, user_id=str(self.user2.id))

        self.assertEqual(response.status_code, 403)

    def test_allows_owner_access_with_string_user_id(self):
        """User can access their own resource even when user_id is a string (URL param)."""
        request = self.factory.get('/fake/')
        request.user = self.user1

        # Simulate how Django URL routing passes user_id as string
        response = self.dummy_view(request, user_id=str(self.user1.id))

        self.assertEqual(response.status_code, 200)

    def _mod_request(self):
        request = self.factory.get('/fake/')
        request.user = self.mod
        return request

    def test_allows_moderator_access_to_regular_user(self):
        response = self.dummy_view(self._mod_request(), user_id=str(self.user1.id))
        self.assertEqual(response.status_code, 200)

    def test_denies_moderator_access_to_other_moderator(self):
        response = self.dummy_view(self._mod_request(), user_id=str(self.mod2.id))
        self.assertEqual(response.status_code, 403)

    def test_denies_moderator_access_to_admin(self):
        response = self.dummy_view(self._mod_request(), user_id=str(self.admin.id))
        self.assertEqual(response.status_code, 403)

    def test_denies_moderator_access_to_missing_user(self):
        response = self.dummy_view(self._mod_request(), user_id='999999')
        self.assertEqual(response.status_code, 403)


class TestAvatarPageAccess(AskbotTestCase):
    """Moderators reach avatar pages only for users they outrank."""

    def setUp(self):
        self.admin = self.create_user('admin_user', status='d')
        self.user = self.create_user('user1', email='user1@example.com')
        self.mod = self.create_user('mod', status='m')
        self.mod2 = self.create_user('mod2', status='m')

    def get_list(self, viewer, owner):
        self.client.login(user_id=viewer.id, method='force')
        url = reverse('askbot_avatar_show_list', kwargs={'user_id': owner.id})
        return self.client.get(url)

    def test_moderator_sees_regular_user_list(self):
        self.assertEqual(self.get_list(self.mod, self.user).status_code, 200)

    def test_moderator_refused_admin_list(self):
        self.assertEqual(self.get_list(self.mod, self.admin).status_code, 403)

    def test_moderator_refused_other_moderator_list(self):
        self.assertEqual(self.get_list(self.mod, self.mod2).status_code, 403)

    @with_settings(ENABLE_GRAVATAR=True)
    def test_confidential_email_hidden_from_moderator(self):
        profile = self.user.askbot_profile
        profile.email_is_confidential = True
        profile.save()

        response = self.get_list(self.mod, self.user)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.user.email)

        response = self.get_list(self.user, self.user)
        self.assertContains(response, self.user.email)

    def test_moderator_sets_default_avatar(self):
        self.user.avatar_type = 'g'
        self.user.save()
        self.client.login(user_id=self.mod.id, method='force')
        url = reverse(
            'askbot_avatar_enable_default_avatar',
            kwargs={'user_id': self.user.id}
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual(self.user.avatar_type, 'n')


def tiny_png():
    buf = io.BytesIO()
    Image.new('RGB', (2, 2), 'red').save(buf, format='PNG')
    return buf.getvalue()


TEMP_MEDIA_ROOT = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class TestAvatarDeleteView(AskbotTestCase):
    """Who may delete an uploaded avatar."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.admin = self.create_user('admin_user', status='d')
        self.user = self.create_user('user1')
        self.user2 = self.create_user('user2')
        self.mod = self.create_user('mod', status='m')
        self.mod2 = self.create_user('mod2', status='m')

    def make_avatar(self, owner):
        avatar = Avatar(user=owner, primary=True)
        avatar.avatar.save('a.png', ContentFile(tiny_png()))
        avatar.save()
        owner.avatar_type = 'a'
        owner.save()
        return avatar

    def post_delete(self, viewer, avatar):
        if viewer:
            self.client.login(user_id=viewer.id, method='force')
        url = reverse('askbot_avatar_delete', kwargs={'avatar_id': avatar.id})
        return self.client.post(url)

    def assert_refused(self, viewer, owner):
        avatar = self.make_avatar(owner)
        response = self.post_delete(viewer, avatar)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Avatar.objects.filter(pk=avatar.pk).exists())

    def assert_deleted(self, viewer, owner):
        avatar = self.make_avatar(owner)
        response = self.post_delete(viewer, avatar)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Avatar.objects.filter(pk=avatar.pk).exists())
        owner.refresh_from_db()
        self.assertEqual(owner.avatar_type, 'n')

    def test_moderator_cannot_delete_admin_avatar(self):
        self.assert_refused(self.mod, self.admin)

    def test_moderator_cannot_delete_other_moderator_avatar(self):
        self.assert_refused(self.mod, self.mod2)

    def test_moderator_deletes_regular_user_avatar(self):
        self.assert_deleted(self.mod, self.user)

    def test_moderator_deletes_own_avatar(self):
        self.assert_deleted(self.mod, self.mod)

    def test_admin_deletes_moderator_avatar(self):
        self.assert_deleted(self.admin, self.mod)

    def test_regular_user_cannot_delete_other_user_avatar(self):
        self.assert_refused(self.user2, self.user)

    def test_anonymous_cannot_delete(self):
        self.assert_refused(None, self.user)

    def test_get_redirects_without_deleting(self):
        avatar = self.make_avatar(self.user)
        self.client.login(user_id=self.user.id, method='force')
        url = reverse('askbot_avatar_delete', kwargs={'avatar_id': avatar.id})
        response = self.client.get(url)
        expected = reverse(
            'askbot_avatar_show_list', kwargs={'user_id': self.user.id}
        )
        self.assertRedirects(response, expected, fetch_redirect_response=False)
        self.assertTrue(Avatar.objects.filter(pk=avatar.pk).exists())
