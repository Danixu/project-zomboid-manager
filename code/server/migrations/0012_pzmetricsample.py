# Generated for the PZ live metrics feature.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('server', '0011_alter_userprofile_options'),
    ]

    operations = [
        migrations.CreateModel(
            name='PzMetricSample',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('timestamp', models.DateTimeField(db_index=True)),
                ('servername', models.CharField(blank=True, default='', max_length=64)),
                ('players', models.IntegerField(default=0)),
                ('zombies_total', models.IntegerField(default=0)),
                ('zombies_simulated', models.IntegerField(default=0)),
                ('zombies_loaded', models.IntegerField(default=0)),
                ('loaded_cells', models.IntegerField(default=0)),
                ('animals_instances', models.IntegerField(default=0)),
                ('fps', models.FloatField(default=0.0)),
                ('memory_used_mb', models.FloatField(default=0.0)),
                ('memory_max_mb', models.FloatField(default=0.0)),
                ('update_period_ms', models.FloatField(default=0.0)),
                ('net_tx_bps', models.FloatField(default=0.0)),
                ('net_rx_bps', models.FloatField(default=0.0)),
                ('packet_loss', models.FloatField(default=0.0)),
                ('kills_today', models.IntegerField(default=0)),
                ('player_deaths_today', models.IntegerField(default=0)),
                ('zombified_today', models.IntegerField(default=0)),
                ('burned_corpses_today', models.IntegerField(default=0)),
            ],
            options={
                'ordering': ['timestamp'],
                'indexes': [models.Index(fields=['servername', 'timestamp'], name='server_pzme_servern_f73940_idx')],
            },
        ),
    ]
