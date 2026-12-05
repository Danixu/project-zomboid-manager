"""User & group management + roles, without using Django admin.

Roles reuse ``django.contrib.auth.models.Group`` (a group IS a role); the
"Roles" section manages which ``auth.Permission``s each group grants, which
Django's permission checks (``has_perm``, ``@permission_required``) honour.
All state changes are POST-only + CSRF + login + permission protected.
"""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth.models import Group, Permission
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from . import audit

User = get_user_model()


# ---------------------------------------------------------------- users
@login_required
@permission_required('auth.change_user', raise_exception=False)
def users(request):
    """List users + groups; create users."""
    users_qs = User.objects.prefetch_related('groups').order_by('username')
    groups = Group.objects.prefetch_related('permissions', 'user_set').order_by('name')
    all_permissions = (
        Permission.objects.select_related('content_type')
        .order_by('content_type__app_label', 'content_type__model', 'codename')
    )
    user_stats = {
        'total': users_qs.count(),
        'active': users_qs.filter(is_active=True).count(),
        'staff': users_qs.filter(is_staff=True).count(),
        'superusers': users_qs.filter(is_superuser=True).count(),
    }
    group_stats = {
        'total': groups.count(),
        'memberships': sum(len(group.user_set.all()) for group in groups),
        'permissions': all_permissions.count(),
    }
    return render(request, 'server/users.html', {
        'users': users_qs,
        'groups': groups,
        'all_permissions': all_permissions,
        'user_stats': user_stats,
        'group_stats': group_stats,
        'tab': request.GET.get('tab', 'users'),
    })


@login_required
@permission_required('auth.add_user', raise_exception=True)
@require_POST
@transaction.atomic
def user_create(request):
    username = (request.POST.get('username') or '').strip()
    email = (request.POST.get('email') or '').strip()
    password = request.POST.get('password') or ''
    if not username:
        messages.error(request, _('Username is required.'))
        return redirect(reverse('server:users'))
    if User.objects.filter(username=username).exists():
        messages.error(request, _('That username already exists.'))
        return redirect(reverse('server:users'))
    user = User(username=username, email=email)
    user.set_password(password)
    user.is_active = True
    user.is_staff = bool(request.POST.get('is_staff'))
    user.is_superuser = bool(request.POST.get('is_superuser'))
    user.save()
    user.groups.set(Group.objects.filter(pk__in=request.POST.getlist('groups')))
    audit.record(request, 'user.create', target=user.username)
    messages.success(request, _('User created.'))
    return redirect(reverse('server:users'))


@login_required
@permission_required('auth.change_user', raise_exception=True)
@require_POST
@transaction.atomic
def user_update(request, pk):
    user = get_object_or_404(User, pk=pk)
    user.username = (request.POST.get('username') or user.username).strip() or user.username
    user.email = (request.POST.get('email') or '').strip()
    user.is_active = bool(request.POST.get('is_active'))
    user.is_staff = bool(request.POST.get('is_staff'))
    user.is_superuser = bool(request.POST.get('is_superuser'))
    user.save()
    user.groups.set(Group.objects.filter(pk__in=request.POST.getlist('groups')))
    new_password = request.POST.get('password') or ''
    if new_password:
        user.set_password(new_password)
        user.save(update_fields=['password'])
    audit.record(request, 'user.update', target=user.username)
    messages.success(request, _('User updated.'))
    return redirect(reverse('server:users'))


@login_required
@permission_required('auth.delete_user', raise_exception=True)
@require_POST
@transaction.atomic
def user_delete(request, pk):
    user = get_object_or_404(User, pk=pk)
    if user == request.user:
        messages.error(request, _('You cannot delete your own account.'))
        return redirect(reverse('server:users'))
    if user.is_superuser and not User.objects.filter(is_superuser=True).exclude(pk=user.pk).exists():
        messages.error(request, _('Cannot delete the last superuser.'))
        return redirect(reverse('server:users'))
    audit.record(request, 'user.delete', target=user.username)
    user.delete()
    messages.success(request, _('User deleted.'))
    return redirect(reverse('server:users'))


# --------------------------------------------------------------- groups
@login_required
@permission_required('auth.add_group', raise_exception=True)
@require_POST
@transaction.atomic
def group_create(request):
    name = (request.POST.get('name') or '').strip()
    if not name:
        messages.error(request, _('Group name is required.'))
    elif Group.objects.filter(name=name).exists():
        messages.error(request, _('That group already exists.'))
    else:
        group = Group.objects.create(name=name)
        if request.user.has_perm('auth.change_permission') and 'permissions' in request.POST:
            group.permissions.set(Permission.objects.filter(pk__in=request.POST.getlist('permissions')))
        audit.record(request, 'group.create', target=group.name)
        messages.success(request, _('Group created.'))
    return redirect(reverse('server:users') + '?tab=groups')


@login_required
@permission_required('auth.delete_group', raise_exception=True)
@require_POST
def group_delete(request, pk):
    group = get_object_or_404(Group, pk=pk)
    audit.record(request, 'group.delete', target=group.name)
    group.delete()
    messages.success(request, _('Group deleted.'))
    return redirect(reverse('server:users') + '?tab=groups')


# ------------------------------------------- group permissions (roles=groups)
@login_required
@permission_required('auth.change_permission', raise_exception=True)
@require_POST
@transaction.atomic
def group_permissions_update(request, pk):
    """Assign `auth.Permission`s to a group (role)."""
    group = get_object_or_404(Group, pk=pk)
    group.permissions.set(Permission.objects.filter(pk__in=request.POST.getlist('permissions')))
    audit.record(
        request,
        'group.permissions',
        target=group.name,
        details=f'{len(request.POST.getlist("permissions"))} permission(s)',
    )
    messages.success(request, _('Permissions updated.'))
    return redirect(reverse('server:users') + '?tab=groups')




@login_required
@permission_required('auth.change_group', raise_exception=True)
@require_POST
@transaction.atomic
def group_update(request, pk):
    """Rename a group + (optionally) set its permissions, in one popup."""
    group = get_object_or_404(Group, pk=pk)
    name = (request.POST.get('name') or '').strip()
    if not name:
        messages.error(request, _('Group name is required.'))
    elif Group.objects.filter(name=name).exclude(pk=group.pk).exists():
        messages.error(request, _('That group already exists.'))
    else:
        group.name = name
        group.save(update_fields=['name'])
        if request.user.has_perm('auth.change_permission') and 'permissions' in request.POST:
            group.permissions.set(Permission.objects.filter(pk__in=request.POST.getlist('permissions')))
        audit.record(request, 'group.update', target=group.name)
        messages.success(request, _('Group updated.'))
    return redirect(reverse('server:users') + '?tab=groups')


@login_required
@permission_required('auth.delete_user', raise_exception=True)
@require_POST
@transaction.atomic
def user_delete_many(request):
    """Delete several users at once. Safe: no self-delete; keep last superuser."""
    ids = request.POST.getlist('user_ids')
    selected = list(User.objects.filter(pk__in=ids))
    if not selected:
        messages.info(request, _('No users selected.'))
        return redirect(reverse('server:users'))

    me = request.user
    to_delete = [u for u in selected if u != me]
    if len(to_delete) < len(selected):
        messages.info(request, _('You cannot delete your own account.'))

    # Ensure at least one superuser remains after deletion.
    superusers_remaining = (
        User.objects.filter(is_superuser=True).exclude(pk__in=[u.pk for u in to_delete]).count()
    )
    if superusers_remaining == 0:
        to_delete = [u for u in to_delete if not u.is_superuser]
        messages.error(request, _('Cannot delete the last superuser.'))

    count = len(to_delete)
    for u in to_delete:
        u.delete()
    if count:
        audit.record(
            request,
            'user.delete_many',
            target=', '.join(u.username for u in to_delete)[:255],
            details=f'{count} user(s)',
        )
        messages.success(request, _('Users deleted.'))
    return redirect(reverse('server:users'))


@login_required
@permission_required('auth.delete_group', raise_exception=True)
@require_POST
@transaction.atomic
def group_delete_many(request):
    """Delete several groups at once. (Membership/permissions cascade.)"""
    ids = request.POST.getlist('group_ids')
    groups = Group.objects.filter(pk__in=ids)
    names = list(groups.values_list('name', flat=True))
    count = len(names)
    if count:
        audit.record(
            request,
            'group.delete_many',
            target=', '.join(names)[:255],
            details=f'{count} group(s)',
        )
        groups.delete()
        messages.success(request, _('Groups deleted.'))
    else:
        messages.info(request, _('No groups selected.'))
    return redirect(reverse('server:users') + '?tab=groups')
