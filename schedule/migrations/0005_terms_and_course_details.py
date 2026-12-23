import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """只新增表格與欄位；資料轉換在 0006，移除舊欄位在 0007。

    分成三個檔案，因為 PostgreSQL 不允許在同一個交易裡先改資料、再改同一張表的結構。
    """

    dependencies = [
        ('schedule', '0004_course_is_required_courseoverride'),
    ]

    operations = [
        migrations.CreateModel(
            name='Term',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('year', models.PositiveSmallIntegerField(verbose_name='學年度')),
                ('number', models.PositiveSmallIntegerField(choices=[(1, '第 1 學期'), (2, '第 2 學期')], verbose_name='學期')),
                ('starts_on', models.DateField(help_text='從這一天起，網站預設顯示這個學期', verbose_name='開始日期')),
                ('data_hash', models.CharField(blank=True, editable=False, max_length=64, verbose_name='匯入資料識別碼')),
            ],
            options={
                'verbose_name': '學期',
                'verbose_name_plural': '學期',
                'ordering': ['starts_on', 'year', 'number'],
                'constraints': [models.UniqueConstraint(fields=('year', 'number'), name='term_unique_year_number', violation_error_message='這個學期已經存在')],
            },
        ),
        migrations.AlterModelOptions(
            name='classgroup',
            options={'ordering': ['sort_order', 'name'], 'verbose_name': '班級', 'verbose_name_plural': '班級'},
        ),
        migrations.AddField(
            model_name='classgroup',
            name='kind',
            field=models.CharField(choices=[('regular', '一般班級'), ('elective', '選課班級'), ('external', '其他學制')], default='regular', max_length=10, verbose_name='類型'),
        ),
        migrations.AddField(
            model_name='classgroup',
            name='sort_order',
            field=models.PositiveSmallIntegerField(default=0, verbose_name='排序'),
        ),
        migrations.AddField(
            model_name='period',
            name='division',
            field=models.CharField(choices=[('day', '日間'), ('night', '進修部')], default='day', max_length=5, verbose_name='部別'),
        ),
        migrations.AddField(
            model_name='period',
            name='number',
            field=models.PositiveSmallIntegerField(null=True, verbose_name='節次'),
        ),
        migrations.AddField(
            model_name='course',
            name='term',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='courses', to='schedule.term', verbose_name='學期'),
        ),
        migrations.AlterField(
            model_name='course',
            name='teacher',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='schedule.teacher', verbose_name='授課教師'),
        ),
        migrations.AddField(
            model_name='course',
            name='teachers',
            field=models.ManyToManyField(blank=True, related_name='courses', to='schedule.teacher', verbose_name='授課教師'),
        ),
        migrations.AddField(
            model_name='course',
            name='choice_group',
            field=models.CharField(blank=True, default='', help_text='同一班同組的必修由學生選一門；一般必修留白', max_length=100, verbose_name='必修分組'),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='course',
            name='category',
            field=models.CharField(blank=True, default='', editable=False, max_length=10, verbose_name='學校選修別'),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='course',
            name='serial',
            field=models.CharField(blank=True, default='', editable=False, max_length=10, verbose_name='開課序號'),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='course',
            name='code',
            field=models.CharField(blank=True, default='', editable=False, max_length=20, verbose_name='開課代碼'),
            preserve_default=False,
        ),
    ]
