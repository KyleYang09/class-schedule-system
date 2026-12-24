from allauth.account import forms as account_forms
from allauth.account.internal.flows.email_verification import consume_email_verification_rate_limit
from allauth.account.internal.flows.email_verification_by_code import (
    EMAIL_VERIFICATION_CODE_SESSION_KEY,
)
from allauth.account.internal.flows.manage_email import email_already_exists
from allauth.core import context
from allauth.socialaccount.forms import SignupForm as SocialSignupForm
from django import forms
from django.contrib.auth.hashers import make_password
from django.db import transaction

from .models import ClassGroup, Profile, Teacher

NONE = 'none'
NEW = 'new'


def _keep_signup(request, data):
    """
    信箱已經註冊過時不會建立帳號，只寄信通知。把註冊資料跟等待中的驗證存在一起，
    使用者在驗證碼頁改成別的信箱時才能接著註冊；驗證結束或取消時會一起清除。
    """
    state = request.session.get(EMAIL_VERIFICATION_CODE_SESSION_KEY)
    if state:
        state['signup'] = data
        request.session.modified = True


class EmailSignupForm(account_forms.SignupForm):
    def try_save(self, request):
        user, response = super().try_save(request)
        if self.account_already_exists:
            _keep_signup(request, {'password': make_password(self.cleaned_data['password1'])})
        return user, response


class LineSignupForm(SocialSignupForm):
    def try_save(self, request):
        user, response = super().try_save(request)
        if self.account_already_exists:
            _keep_signup(request, {'sociallogin': self.sociallogin.serialize()})
        return user, response


class ChangeEmailForm(account_forms.ChangeEmailForm):
    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_email(self):
        email = self.cleaned_data['email']
        if self.email and email.lower() == self.email.lower():
            raise forms.ValidationError('這就是目前的信箱，請輸入另一個信箱')
        if not consume_email_verification_rate_limit(context.request, email, dry_run=True):
            raise forms.ValidationError('剛才已經寄信到這個信箱，請等 10 秒再試')
        # allauth 沒有傳入 user，會把自己先前填過的信箱也當成「已經註冊過」
        email, self.account_already_exists = email_already_exists(email, user=self.user)
        return email


class EmailCodeForm(account_forms.ConfirmEmailVerificationCodeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        code = self.fields['code']
        code.label = '驗證碼'
        code.error_messages['required'] = '請輸入信中的 6 位數驗證碼'
        code.widget.attrs.update({
            'inputmode': 'numeric',
            'placeholder': '6 位數字',
            'autofocus': True,
            'class': 'auth-code',
        })


class DeleteAccountForm(forms.Form):
    """有密碼的帳號輸入密碼；只用 LINE 登入的帳號沒有密碼，改輸入自己的信箱。"""

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if user.has_usable_password():
            self.fields['confirmation'] = forms.CharField(
                label='輸入密碼以確認', strip=False,
                widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}),
                error_messages={'required': '請輸入密碼'},
            )
        else:
            self.fields['confirmation'] = forms.CharField(
                label='輸入你的信箱以確認',
                widget=forms.EmailInput(attrs={'autocomplete': 'off'}),
                error_messages={'required': '請輸入你的信箱'},
            )

    def clean_confirmation(self):
        value = self.cleaned_data['confirmation']
        if self.user.has_usable_password():
            if not self.user.check_password(value):
                raise forms.ValidationError('密碼不正確')
        elif value.lower() != self.user.email.lower():
            raise forms.ValidationError('信箱不相符，請輸入上面顯示的信箱')
        return value

    def save(self):
        with transaction.atomic():
            # 自己新增、還沒核准也沒有課的教師姓名只跟這個帳號有關，一起刪除
            unused = list(
                self.user.created_teachers.filter(is_approved=False, courses__isnull=True)
                .values_list('pk', flat=True)
            )
            self.user.delete()
            Teacher.objects.filter(pk__in=unused, profiles__isnull=True).delete()


class OnboardingForm(forms.Form):
    role = forms.ChoiceField(
        label='身分',
        choices=Profile.Role.choices,
        widget=forms.RadioSelect,
        error_messages={'required': '請選擇你的身分'},
    )
    class_choice = forms.ChoiceField(label='班級', required=False)
    teacher_choice = forms.ChoiceField(label='教師', required=False)
    new_teacher_name = forms.CharField(label='你的姓名', max_length=50, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['class_choice'].choices = [
            ('', '請選擇班級'),
            *[(str(group.pk), group.name) for group in ClassGroup.objects.filter(kind=ClassGroup.Kind.REGULAR)],
            (NONE, '我不在列表中'),
        ]
        self.fields['teacher_choice'].choices = [
            ('', '請選擇你的姓名'),
            *[(str(teacher.pk), teacher.name) for teacher in Teacher.objects.filter(is_approved=True)],
            (NEW, '找不到我，我要新增'),
        ]

    def clean(self):
        data = super().clean()
        role = data.get('role')
        if role == Profile.Role.STUDENT:
            if not data.get('class_choice'):
                self.add_error('class_choice', '請選擇班級，不在列表中請選「我不在列表中」')
        elif role == Profile.Role.TEACHER:
            choice = data.get('teacher_choice')
            if not choice:
                self.add_error('teacher_choice', '請選擇你的姓名，找不到請選「找不到我，我要新增」')
            elif choice == NEW:
                name = (data.get('new_teacher_name') or '').strip()
                if not name:
                    self.add_error('new_teacher_name', '請輸入你的姓名')
                elif Teacher.objects.filter(name__iexact=name, is_approved=True).exists():
                    self.add_error(
                        'new_teacher_name',
                        '已有同名的教師，請從清單選擇；若是同名不同人，請在姓名後加註，例如「王小明（資工）」',
                    )
                else:
                    data['new_teacher_name'] = name
        return data

    def save(self, user):
        role = self.cleaned_data['role']
        with transaction.atomic():
            if role == Profile.Role.STUDENT:
                choice = self.cleaned_data['class_choice']
                return Profile.objects.create(
                    user=user,
                    role=role,
                    class_group=None if choice == NONE else ClassGroup.objects.get(pk=choice),
                )
            choice = self.cleaned_data['teacher_choice']
            if choice == NEW:
                name = self.cleaned_data['new_teacher_name']
                # 等待核准的姓名不在清單裡；同一位老師換一種方式註冊時，沿用先前新增的那一筆
                teacher = Teacher.objects.filter(name__iexact=name, is_approved=False).first()
                if teacher is None:
                    teacher = Teacher.objects.create(name=name, is_approved=False, created_by=user)
            else:
                teacher = Teacher.objects.get(pk=choice)
            return Profile.objects.create(user=user, role=role, teacher=teacher)
