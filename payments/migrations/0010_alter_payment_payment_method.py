from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('payments', '0009_mpesapayment_remove_payment_updated_at_and_more'),
    ]

    operations = [
        migrations.AlterField(
            model_name='payment',
            name='payment_method',
            field=models.CharField(choices=[('CASH', 'Cash'), ('MPESA', 'M-Pesa'), ('PAYSTACK', 'Paystack')], max_length=10),
        ),
    ]
