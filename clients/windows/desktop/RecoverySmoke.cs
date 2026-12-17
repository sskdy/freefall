using System;
namespace Freefall
{
    sealed partial class App
    {
        void CheckRecovery()
        {
            var retry = new Recovery();
            if (retry.Delay(false, false) != null || retry.Delay(true, true) != null)
                throw new InvalidOperationException("Unsafe retry");
            int previous = 0;
            for (int i=0; i<Recovery.Attempts; i++) {
                int? value = retry.Delay(true, false);
                if (!value.HasValue || value.Value <= previous) throw new InvalidOperationException("Invalid retry policy");
                previous = value.Value;
            }
            if (retry.Delay(true, false).HasValue) throw new InvalidOperationException("Retry limit");
            var wizard = Load("Setup.xaml");
            if (wizard.FindName("Steps") == null || wizard.FindName("Report") == null)
                throw new InvalidOperationException("Missing setup controls");
        }
    }
}
