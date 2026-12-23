import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('schedule', '0006_convert_existing_data'),
    ]

    operations = [
        migrations.RemoveConstraint(model_name='slot', name='slot_unique_class_time'),
        migrations.RemoveConstraint(model_name='slot', name='slot_unique_teacher_time'),
        migrations.RemoveConstraint(model_name='slot', name='slot_unique_room_time'),
        migrations.RemoveField(model_name='slot', name='class_group'),
        migrations.RemoveField(model_name='slot', name='teacher'),
        migrations.AlterModelOptions(
            name='slot',
            options={'ordering': ['weekday', 'period__division', 'period__number'], 'verbose_name': '上課時段', 'verbose_name_plural': '上課時段'},
        ),
        migrations.AddConstraint(
            model_name='slot',
            constraint=models.UniqueConstraint(fields=('course', 'weekday', 'period'), name='slot_unique_course_time', violation_error_message='這門課在這個時段已經有紀錄'),
        ),
        migrations.RemoveConstraint(model_name='course', name='course_unique_per_class'),
        migrations.RemoveField(model_name='course', name='teacher'),
        migrations.AlterField(
            model_name='course',
            name='term',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='courses', to='schedule.term', verbose_name='學期'),
        ),
        migrations.AlterModelOptions(
            name='course',
            options={'ordering': ['class_group__sort_order', 'class_group__name', 'name', 'id'], 'verbose_name': '課程', 'verbose_name_plural': '課程'},
        ),
        migrations.AddConstraint(
            model_name='course',
            constraint=models.UniqueConstraint(condition=models.Q(('serial', ''), _negated=True), fields=('term', 'class_group', 'serial'), name='course_unique_term_class_serial'),
        ),
        migrations.AlterModelOptions(
            name='period',
            options={'ordering': ['division', 'number'], 'verbose_name': '節次', 'verbose_name_plural': '節次'},
        ),
        migrations.RemoveConstraint(model_name='period', name='period_end_after_start'),
        migrations.RemoveField(model_name='period', name='code'),
        migrations.AlterField(
            model_name='period',
            name='number',
            field=models.PositiveSmallIntegerField(verbose_name='節次'),
        ),
        migrations.AlterField(
            model_name='period',
            name='start_time',
            field=models.TimeField(blank=True, null=True, verbose_name='開始時間'),
        ),
        migrations.AlterField(
            model_name='period',
            name='end_time',
            field=models.TimeField(blank=True, null=True, verbose_name='結束時間'),
        ),
        migrations.AddConstraint(
            model_name='period',
            constraint=models.UniqueConstraint(fields=('division', 'number'), name='period_unique_division_number', violation_error_message='這個部別已有相同節次'),
        ),
        migrations.AddConstraint(
            model_name='period',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('end_time__isnull', True), ('start_time__isnull', True)), models.Q(('end_time__gt', models.F('start_time')), ('end_time__isnull', False), ('start_time__isnull', False)), _connector='OR'), name='period_times_valid', violation_error_message='結束時間必須晚於開始時間，或兩個都留白'),
        ),
        migrations.AlterModelOptions(
            name='courseoverride',
            options={'ordering': ['course__class_group__name', 'course__name'], 'verbose_name': '個人加選', 'verbose_name_plural': '個人加選'},
        ),
        migrations.RemoveField(model_name='courseoverride', name='action'),
    ]
