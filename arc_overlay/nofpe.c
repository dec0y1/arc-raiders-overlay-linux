/* LD_PRELOAD shim for the tesseract CLI (see read_title in ingame.py).
 *
 * tesseract 5.3.4's main() calls feenableexcept(FE_DIVBYZERO|FE_OVERFLOW|FE_INVALID).
 * With --psm 7 and a char whitelist, a word whose characters are all rejected gets
 * certainty -FLT_MAX; two of them overflow the sum in Textord::CleanupSingleRowResult
 * (textord.cpp:276) and the process dies with SIGFPE - one core dump per junk read.
 * Making the call a no-op lets the overflow become -inf, which that code handles.
 *
 * Build: gcc -shared -fPIC -O2 -o nofpe.so nofpe.c
 */
int feenableexcept(int excepts) { (void)excepts; return 0; }
