
def lzc(Signal, history = False):#, exhaustive = True, Primitive = False):
	'''This function receives a string as Signal and returns the number of production processes c
	required to reconstruct the signal in an exhaustive process accordingly to Lempel & Ziv 1976 article'''

	i, j = 0, 1 	# base, extention = end positions of S and of Q;
	c = 1			# c = counter of production steps required

	Signal = ''.join(map(str,Signal))

	S = Signal[i]
	Q = Signal[j]

	lenSignal = len(Signal)
	Es = [Signal[0]] # list of exhaustive history of S

	while True:

		sqpi = ''.join((S,Q[0:-1]))

		if Q in sqpi: #Q  is reproducible from SQpi
			j+=1
			Q = ''.join((Q, Signal[j])) #add the next element of Signal to

		else: #Q is not reproducible from SQpi
			Es.append(Q)
			i += j - i #Increase the base position by the lenght of Q
			c += 1 #increase the counter
			S = Signal[0:i+1] #right boundary is not inclusive
			j = i + 1
			Q = Signal[j:j+1]

		if j >= lenSignal-1:
			Es.append(Q)
			c += 1
			break

	if history:
		return c, Es
	else:
		return c

def lzw(string, history = False):
	'''
	Modified from Shartner's Lempel-Ziv-Welch compression of binary input string, e.g. string='0010101'.
	It outputs the size of the dictionary of binary words.
	'''
	string = ''.join(map(str,string)) #added. convert to string the input string
	d={}
	w = ''
	for c in string:
		wc = w + c
		if wc in d:
			w = wc
		else:
			d[wc]=wc
			w = c
	if history:
		return (len(d), list(d)) #added
	else:
		return len(d)


def binarize(Signal, binary = True, trinary = False, mean = False, median = False, percentile = False, threshold = False):
	"""This function does thresholding to Signal. Return a np.array of the same dimentions in binary (0,1) or trinary (-1,0,1)
	Threshold(s) can be manually inputed or deffined by the mean, median or a particular percentile of the signal´s distribution.

	Input Signal must be a list (or other iterable) containing numbers

	Binary and trinary are mutually exclusive booleans;	mean, median and percentile are mutually exclusive
	percentile accepts one or two numbers from 0 to 100 for binary and trinary methods respectively
	threshold accepts one or two numbers for binary and trinary methods respectively. if a threshold is
	inputed it overwrites all other inputs except binary/trinary
	Writen for Python 3.7.2 the 22 of March of 2019

	binary-trinary could be treated as a integer instead of two boolean variables.
	A more scalable solution for x-narization could be developed also	"""

	try:
		numpy
	except:
		import numpy as np

	Signal = np.array(Signal)

	#Define threshold
	if threshold:
		th = threshold
	else:

		if (not binary and not trinary): #by default binary
			binary = True
		if  (not mean and not median and not percentile):#by default median
			median = True

		if binary:
			if mean:
				th = np.mean(Signal)
			elif median:
				th = np.median(Signal)
			elif percentile:
				th = np.percentile(Signal, percentile)
		elif trinary:
			if not percentile:
				th = [np.percentile(Signal,33.33), np.percentile(Signal,66.67)]
			else:
				th = [np.percentile(Signal,percentile[0]), np.percentile(Signal,percentile[1])]

	#Define output values
	if binary:
		return 1*(np.greater(Signal,th))
	elif trinary:
		low = np.less(Signal,th[0]) #logic array of those in the upper category
		up = np.greater(Signal,th[1])
		return (-1*low + 1*up)


def Split(Signal, fs, winLenght, overlap):
	''' Signal = the signal to split in sliding windows
	fs = sampling frequency in Hz
	winLenght = lenght of each window in seconds
	overlap = overlap ratio: 0.7 = 70% overlap
	return a np.array with dims win,time '''

	import numpy as np
	Signal = np.array(Signal)
	headMsg = 'Function Split says: '

	#calculate signal and win variables
	nPtsSignal		= len(Signal)
	nPtsWin 		= int(winLenght*fs)		#not necesarily an integer

	#check if winlenght{secs} gives an integer nPoints
	if nPtsWin%1 != 0:
		nPtsWin = int(nPtsWin)
		print(headMsg,'nPtsWin was rounded down')

	nPtsJump = nPtsWin*(1-overlap)
	nWins = 1 + int((nPtsSignal - nPtsWin)/nPtsJump)

	if ((nPtsSignal - nPtsWin)%nPtsJump) != 0:
		pass
		#print(headMsg, str((nPtsSignal - nPtsWin)%nPtsJump), ' points left unused at the right end of Signal')

	Output = np.zeros((nWins, nPtsWin))
	for w in range(nWins):
		p0 = int(w*nPtsJump)
		Output[w,:] = Signal[p0:p0+nPtsWin]

	return Output

def Vocab(Signal, sort = False):
	'''This function receives a 1-D list/np.array of strings/numbers or a single string/list with a string containing a
	sequence (1's and 0's or any other) and outputs all possible not duplicated subsequences (conserving order) of it.
	It delivers two outputs: (list of subsequences, number of elements of list). It also can output the list in sorted
	order by nuber of elements.'''

	Signal = ''.join(map(str, Signal)) #convert list or np.array into a unique string
	Output = set()
	for i in range(len(Signal)):
		#[i+i for i in range(300)]
		[Output.update(Signal[i:j]) for j in range(i+1,1+len(Signal))]

	#Sort if approapiated
	if sort:
		Output = sorted(list(Output), key=len)
		return(Output, len(Output))
	else:
		return(len(Output))


def normalizeLZ(Vector, nPtsCalc, algorithm ='lzc', nSymbols = 2):
	'''Receives a vector of uncorrected LZ values {Vector}, the lenght of the sequence from which they
		where calculated {ntsCalc}, the type of algorithm used {algorithm} and the number of symbols on
		the original sequence(by default binary) {nSymbols}
		'lzc' = Lempel-Ziv 76 algorithm
		'lzw' = shartner's implementation of 1985 Lempel-Ziv-Welch
		Returns the normalized version of Vector
	'''
	import numpy as np
	from numpy import random

	Vector = np.array(Vector).astype(float)
	if algorithm == 'lzc': #includes possible different nSymbols
		corr = nPtsCalc/(np.log2(nPtsCalc)/np.log2(nSymbols))
		return (Vector/corr)

	elif algorithm == 'lzw' and nSymbols == 2: #perhaps precalculate these values, it takes a while to do all the shuffling
		dummySignal = np.concatenate([np.ones(int(nPtsCalc/2)), np.zeros(int(nPtsCalc/2))]) #halfOnes halfZeros
		corr = np.mean([lzw(dummySignal) for i in range(200) if not np.random.shuffle(dummySignal)])
		return np.array([Vector[idx]/corr for idx in range(len(Vector))])
	else:
		print('Function NormalizeLZ says: input mode not understood/implemented')
		return(None)

def get_LZc(signal): #simple wraper of all the above
	binSignal = binarize(signal) #binary, median by default
	Cn = lzc(binSignal)
	out = normalizeLZ(Cn, nPtsCalc = len(signal))
	return(out)


def jLZc(signals):
	'''
	Calculate the joint LZ complexity of 2 or 3 signals
	'''
	import numpy as np

	nSignals = len(signals)
	if nSignals == 2:
		s1 = signals[0]
		s2 = signals[1]

		b_s1 = binarize(s1)
		b_s2 = binarize(s2)


		b_joint = np.array(2*b_s1 + b_s2)

		print("hola")
		Cn = lzc(b_joint, history = False)
		#jLZc = normalizeLZ(Cn, nPtsCalc = len(s1), nSymbols = 2)#4
		#jLZc = Cn
		return(Cn)
		#return(jLZc)

	if nSignals == 3:
		s1 = signals[0]
		s2 = signals[1]
		s3 = signals[2]

		b_s1 = binarize(s1)
		b_s2 = binarize(s2)
		b_s3 = binarize(s3)

		b_joint = np.array(4*b_s1 + 2*b_s2 + b_s3)

		Cn = lzc(b_joint, history = False)
		#jLZc = normalizeLZ(Cn, nPtsCalc = len(s1), nSymbols = 2)#8
		return(Cn)
		#return(jLZc)
