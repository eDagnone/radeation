_NAMES = {name.casefold(): name for name in (
    'tRL tWL tCL tCWL tRAS tRC tRP tRRD tRFC tWR tRTP tFAW t32AW '
    'tRCD tRCDRD tRCDWR tRRDS tRRDL tWTRS tWTRL tCCDS tCCDL '
    'tCKSRE tCKSRX tCKE tREFI tRFCpb tRREFD tMRD tMOD tXS '
    'tXSMRS tXP tPD tCPDED tR2W tR2R tW2R tRBS tCRCWL tCRCRL '
    'tNOPW tNOPR tRP_WRA tRP_RDA tRCDWA tRCDRA '
    'tREDC tWEDC tWDATATR tADR tFCKTR tWT2RT tARF2T tT2ROW tLD2LD'
).split()}
_NAMES.update(trcdr='tRCDRD', trcdw='tRCDWR', faw='tFAW')


def timing_name(name: str) -> str:
    """Return a standard timing symbol when its source spelling is known."""
    return _NAMES.get(name.casefold(), name)


HBM_TIMING_NAMES = {
    **{name: 't' + name for name in (
        'CL RAS RCDRD RCDWR RRDS RRDL RTP FAW CWL WTRS WTRL WR '
        'RREFD MRD MOD XS XSMRS PD CKSRE CKSRX XP CPDED CKE RFC'
    ).split()},
    'RCAb': 'tRCab', 'RCPb': 'tRCpb', 'RPAb': 'tRPab', 'RPPb': 'tRPpb',
    'RFCPB': 'tRFCpb',
}


MODE_REGISTER_TIMING_NAMES = {
    'WR': 'tWR', 'CWL': 'tCWL', 'WL': 'tWL', 'RAS': 'tRAS',
    'CRCWL': 'tCRCWL', 'CRCRL': 'tCRCRL',
    'CL_hi_bit': 'tCL_hi_bit', 'CL_lo_bits': 'tCL_lo_bits',
    'WLmrs': 'tWLmrs', 'CLmrs_lo': 'tCLmrs_lo',
    'CL_EHF': 'tCL_EHF', 'WR_EHF': 'tWR_EHF',
}


def stored_timing_description(name: str, source: str, *, mode_register: bool = False) -> str:
    """Describe a conversion attempt without treating a layout as a cycle decoder."""
    if mode_register:
        conversion = (
            'time_seconds = decoded_cycles / command_clock_Hz. '
            'Decode the complete mode-register timing using the fitted memory datasheet, '
            'including split fields and reserved codes. Do not assume value is a cycle count. '
            'The required lookup is not established by this source.')
    else:
        conversion = (
            'Candidate time_seconds = value / command_clock_Hz only if the encoding '
            'counts command-clock cycles directly. Conversion unverified: this source '
            'does not establish the cycle scale, bias or clock domain.')
    return (f'{name} stored encoding. {conversion} '
            'Use the actual command clock in Hz for the active strap, not the data '
            f'transfer rate or strap selection boundary. Evidence: {source}.')
